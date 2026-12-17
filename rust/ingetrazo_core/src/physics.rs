// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
//! Rigid bodies for the games engine (`core/physics.py`), on Rapier.
//!
//! Metres, seconds, kilograms, Z up. Everything that goes in or out is in
//! WORLD coordinates and double precision; Rapier works in single
//! precision, so the world keeps an `origin` and simulates around it. A
//! georeferenced model 8 000 km from zero moves exactly as one at zero.
//!
//! A model's triangles have no thickness and no reliable winding, so a
//! static mesh is two-sided: a body stays on the side it came from. Three
//! things keep it there: contacts begin a little before touching, every
//! fast body is swept against what is fixed, and no centre of mass is let
//! through it (`hold_back`).
//!
//! `World` is plain Rust (its tests are at the end); `PhysicsWorld` is the
//! Python class around it. Every call into Rapier that could panic goes
//! through `guarded`: Python gets a RuntimeError, never a crash.

use std::collections::{HashMap, HashSet};
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::Mutex;

use numpy::{AllowTypeChange, PyArray1, PyArray3, PyArrayLikeDyn, PyArrayMethods,
            PyReadonlyArray1, PyUntypedArrayMethods};
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use rapier3d::glamx::{DMat3, DQuat, DVec3};
use rapier3d::parry::bounding_volume::BoundingSphere;
use rapier3d::parry::query::details::{contact_manifolds_trimesh_shape_shapes,
                                      contact_support_map_support_map_with_params,
                                      NormalConstraints, NormalConstraintsPair};
use rapier3d::parry::query::gjk::{GJKResult, VoronoiSimplex};
use rapier3d::parry::query::{ClosestPoints, Contact, ContactManifoldsWorkspace,
                             DefaultQueryDispatcher, NonlinearRigidMotion,
                             PersistentQueryDispatcher, PointQuery, QueryDispatcher, RayCast,
                             ShapeCastHit, ShapeCastOptions, ShapeDistance, ShapeIntersection,
                             TrackedContact, Unsupported};
use rapier3d::parry::shape::{ConvexPolyhedron, FeatureId, PackedFeatureId, PolygonalFeature,
                             PolygonalFeatureMap, Shape, SupportMap};
use rapier3d::prelude as rp;
use rayon::prelude::*;

/// The simulation step aimed at, in seconds. A call simulates exactly the
/// time it is given, in equal steps near this one: fixed steps would leave
/// a frame now and then with nothing moved.
const STEP: f64 = 1.0 / 60.0;
/// The longest step, and the most of them in one call; the time beyond is
/// dropped, so that a slow machine slows the game down instead of falling
/// ever further behind.
const LONGEST: f64 = 1.0 / 48.0;
const MAX_STEPS: usize = 4;
/// Time shorter than this waits for the next call.
const SHORTEST: f64 = 1.0 / 240.0;
/// How far a matrix may be from a pure rotation (its columns' lengths and
/// angles), so that one kept in single precision still passes.
const RIGID_TOLERANCE: f64 = 1e-4;
/// Largest coordinate and size taken, in metres from the origin.
const REACH: f64 = 1e7;
/// Spin lost per second by round bodies: nothing else stops a ball that
/// rolls on level ground.
const ROLLING_LOSS: f32 = 0.5;
/// Sides of the prism a cylinder is: within 0.6 % of the circle. Lying down,
/// it stays still on slopes under 7 degrees.
const CYLINDER_SIDES: usize = 24;
/// Solver iterations in a step, and how stiff contacts are (Hz; a quarter
/// of the iterations' own rate in the longest step is the most that stays
/// calm). With Rapier's own 4 and 30 each course of a wall sinks more than
/// 1 mm into the one below; with these, an eighth of that.
const ITERATIONS: usize = 8;
const STIFFNESS: f32 = 90.0;
/// Passes over the contacts in each iteration, with and without the push
/// out of overlaps, and how near (m) contacts begin. With Rapier's 1, 1 and
/// 2 cm the corners of what lands flat are not evened out: a box dropped
/// from 1 to 6 m ended up to 6 cm aside, and small drums tipped over.
const PASSES: usize = 2;
const NEAR: f32 = 0.01;
/// A centre of mass this near a sheet (m) has reached it.
const THROUGH: f32 = 1e-4;
/// Half the speed (m/s, spin included: Rapier halves what it measures) and
/// the seconds under it after which a body falls asleep. With Rapier's 0.05
/// a stone creeping somewhere in a heap keeps all of it awake for minutes;
/// with its half second, a post leaning just past its balance would stop
/// there.
const CALM: f32 = 0.1;
const CALM_FOR: f32 = 1.0;

/// Cosine of the lean (half a degree) up to which a face counts as flat on
/// what it touches.
const LEVEL: f32 = 0.99996;
/// Above these faces a hull is not measured along every one.
const MANY_FACES: usize = 32;
/// The most parts in one compound.
const MOST_PARTS: usize = 256;

type Mat = [[f64; 4]; 4];
type Manifold = rp::ContactManifold;

// ---- Errors -------------------------------------------------------------

#[derive(Clone, Debug, PartialEq)]
pub enum Error {
    /// What the caller passed cannot be (``ValueError``).
    Value(String),
    /// The engine failed inside (``RuntimeError``).
    Broken(String),
}

type Result<T> = std::result::Result<T, Error>;

impl From<Error> for PyErr {
    fn from(e: Error) -> PyErr {
        match e {
            Error::Value(m) => PyValueError::new_err(m),
            Error::Broken(m) => PyRuntimeError::new_err(m),
        }
    }
}

fn bad<T>(m: impl Into<String>) -> Result<T> {
    Err(Error::Value(m.into()))
}

/// `f`, with a panic of the engine's turned into an error.
fn guarded<T>(f: impl FnOnce() -> T) -> Result<T> {
    catch_unwind(AssertUnwindSafe(f)).map_err(|p| {
        let why = p.downcast_ref::<&str>().map(|s| s.to_string())
            .or_else(|| p.downcast_ref::<String>().cloned())
            .unwrap_or_default();
        Error::Broken(format!("the physics engine failed: {why}"))
    })
}

fn finite3(v: [f64; 3], what: &str) -> Result<DVec3> {
    if v.iter().all(|x| x.is_finite()) {
        Ok(DVec3::from_array(v))
    } else {
        bad(format!("{what} must be finite numbers"))
    }
}

fn size(v: f64, what: &str) -> Result<f32> {
    if v.is_finite() && v > 0.0 && v <= REACH && v as f32 > 0.0 {
        Ok(v as f32)
    } else {
        bad(format!("{what} must be a finite number above zero"))
    }
}

fn vec3(v: DVec3) -> rp::Vector {
    v.as_vec3()
}

// ---- Poses --------------------------------------------------------------

/// The rotation and translation of a rigid 4x4 matrix.
fn rigid(m: &Mat) -> Result<(DQuat, DVec3)> {
    if m.iter().flatten().any(|x| !x.is_finite()) {
        return bad("matrix must be of finite numbers");
    }
    let off = |a: f64, b: f64| (a - b).abs() > RIGID_TOLERANCE;
    if off(m[3][0], 0.0) || off(m[3][1], 0.0) || off(m[3][2], 0.0) || off(m[3][3], 1.0) {
        return bad("matrix must have 0, 0, 0, 1 as its last row");
    }
    let col = |j: usize| DVec3::new(m[0][j], m[1][j], m[2][j]);
    let r = DMat3::from_cols(col(0), col(1), col(2));
    let g = r.transpose() * r;
    let unit = g.to_cols_array().iter().zip(DMat3::IDENTITY.to_cols_array())
        .all(|(a, b)| !off(*a, b));
    if !unit || r.determinant() < 0.0 {
        return bad("matrix must be a rotation and a translation (no scale, shear or mirror)");
    }
    Ok((DQuat::from_mat3(&r).normalize(), col(3)))
}

/// A quaternion of Rapier's as an exact rotation in double precision.
fn turn(q: rp::Rotation) -> DQuat {
    q.as_dquat().normalize()
}

// ---- Hulls --------------------------------------------------------------

/// A convex solid that stands on the whole of its faces.
///
/// Parry's own touches with the first four corners of a face, whichever
/// they are: an eight-sided column would stand on one half of its foot.
/// This is the same solid in all but that: of a face with more corners it
/// gives the one nearest to the contact and the three that, with it, take in
/// most of the face.
#[derive(Clone)]
struct Hull {
    solid: ConvexPolyhedron,
}

impl Hull {
    fn shape(points: &[rp::Vector]) -> Option<rp::SharedShape> {
        let solid = guarded(|| ConvexPolyhedron::from_convex_hull(points)).ok().flatten()?;
        Some(rp::SharedShape::new(Hull { solid }))
    }

    /// The face looking most towards `dir`, by its four best corners.
    fn foot(&self, dir: rp::Vector, hint: Option<rp::Vector>, out: &mut PolygonalFeature) {
        let faces = self.solid.faces();
        let mut best = (0, f32::NEG_INFINITY);
        for (i, f) in faces.iter().enumerate() {
            let d = f.normal.dot(dir);
            if d > best.1 {
                best = (i, d);
            }
        }
        let face = &faces[best.0];
        let first = face.first_vertex_or_edge as usize;
        let many = face.num_vertices_or_edges as usize;
        let ring = &self.solid.vertices_adj_to_face()[first..first + many];
        let edges = &self.solid.edges_adj_to_face()[first..first + many];
        let at = |i: usize| self.solid.points()[ring[i] as usize];
        let mut pick = [0, 1, 2, 3];
        if many > 4 {
            let middle = (0..many).map(at).sum::<rp::Vector>() / many as f32;
            let end = |d: rp::Vector| {
                (0..many).map(|i| (i, (at(i) - middle).dot(d)))
                    .fold((0, f32::NEG_INFINITY), |a, b| if b.1 > a.1 { b } else { a }).0
            };
            let towards = hint.map(|h| h - middle).map(|h| h - face.normal * h.dot(face.normal))
                .and_then(|h| h.try_normalize()).unwrap_or(at(0) - middle);
            let a = end(towards);
            let along = at(a) - middle;
            let across = face.normal.cross(along);
            pick = [a, end(across), end(-along), end(-across)];
            if face.normal.dot(dir) < LEVEL {
                // Leaning on its rim: the corners it will roll on to next.
                let near = (many / 8).max(1);
                (pick[1], pick[3]) = ((a + near) % many, (a + many - near) % many);
            }
            // Round the face in its own order, as Parry expects them.
            pick.sort_unstable();
        }
        let mut n = 0;
        for k in 0..many.min(4) {
            if k > 0 && pick[k] == pick[k - 1] {
                continue;
            }
            out.vertices[n] = at(pick[k]);
            out.vids[n] = PackedFeatureId::vertex(ring[pick[k]]);
            out.eids[n] = PackedFeatureId::edge(edges[pick[k]]);
            n += 1;
        }
        out.fid = PackedFeatureId::face(best.0 as u32);
        out.num_vertices = n;
    }
}

impl SupportMap for Hull {
    fn local_support_point(&self, dir: rp::Vector) -> rp::Vector {
        self.solid.local_support_point(dir)
    }
}

impl PolygonalFeatureMap for Hull {
    fn local_support_feature(&self, dir: rp::Vector, out: &mut PolygonalFeature) {
        self.foot(dir, None, out);
    }

    fn local_support_feature_toward(&self, dir: rp::Vector, hint: rp::Vector,
                                    out: &mut PolygonalFeature) {
        self.foot(dir, Some(hint), out);
    }

    fn is_convex_polyhedron(&self) -> bool {
        true
    }
}

impl RayCast for Hull {
    fn cast_local_ray_and_get_normal(&self, ray: &rp::Ray, reach: f32, solid: bool)
        -> Option<rp::RayIntersection> {
        self.solid.cast_local_ray_and_get_normal(ray, reach, solid)
    }
}

impl PointQuery for Hull {
    fn project_local_point(&self, p: rp::Vector, solid: bool) -> rp::PointProjection {
        self.solid.project_local_point(p, solid)
    }

    fn project_local_point_and_get_feature(&self, p: rp::Vector)
        -> (rp::PointProjection, FeatureId) {
        self.solid.project_local_point_and_get_feature(p)
    }
}

impl Shape for Hull {
    fn compute_local_aabb(&self) -> rp::Aabb {
        self.solid.local_aabb()
    }

    fn compute_local_bounding_sphere(&self) -> BoundingSphere {
        self.solid.local_bounding_sphere()
    }

    fn compute_aabb(&self, position: &rp::Pose) -> rp::Aabb {
        self.solid.aabb(position)
    }

    fn clone_dyn(&self) -> Box<dyn Shape> {
        Box::new(self.clone())
    }

    fn scale_dyn(&self, scale: rp::Vector, _: u32) -> Option<Box<dyn Shape>> {
        Some(Box::new(Hull { solid: self.solid.clone().scaled(scale)? }))
    }

    fn mass_properties(&self, density: f32) -> rp::MassProperties {
        self.solid.mass_properties(density)
    }

    fn shape_type(&self) -> rp::ShapeType {
        self.solid.shape_type()
    }

    /// The solid itself: the sweep of fast bodies goes by it.
    fn as_typed_shape(&self) -> rp::TypedShape<'_> {
        self.solid.as_typed_shape()
    }

    fn ccd_thickness(&self) -> f32 {
        self.solid.ccd_thickness()
    }

    fn ccd_angular_thickness(&self) -> f32 {
        self.solid.ccd_angular_thickness()
    }

    fn is_convex(&self) -> bool {
        true
    }

    fn as_support_map(&self) -> Option<&dyn SupportMap> {
        Some(self)
    }

    fn as_polygonal_feature_map(&self) -> Option<(&dyn PolygonalFeatureMap, f32)> {
        Some((self, 0.0))
    }

    fn feature_normal_at_point(&self, _: u32, feature: FeatureId, _: rp::Vector)
        -> Option<rp::Vector> {
        self.solid.feature_normal(feature)
    }
}

// ---- Touching -----------------------------------------------------------

/// Finds where bodies touch: as Rapier does, but for hulls.
///
/// Rapier takes the direction a hull touches along from the vector between
/// its closest points. Of two solids all but touching that vector is nearly
/// zero, and in single precision its direction is noise: a hull at rest was
/// pushed sideways, and one landing flat was struck on a corner. Here the
/// gap is measured along every face of the two, which is exact however small
/// it is, and that vector is only followed where it parts them further than
/// any face does (edge against edge).
struct Touch;

/// The faces and corners of the solids `Touch` handles itself.
enum Solid<'a> {
    Hull(&'a Hull),
    Box(rp::Vector),
    Triangle(&'a rp::Triangle),
}

impl<'a> Solid<'a> {
    fn of(s: &'a dyn Shape) -> Option<Self> {
        if let Some(h) = s.as_shape::<Hull>() {
            return Some(Solid::Hull(h));
        }
        if let Some(c) = s.as_shape::<rp::Cuboid>() {
            return Some(Solid::Box(c.half_extents));
        }
        s.as_shape::<rp::Triangle>().map(Solid::Triangle)
    }

    /// The corner furthest along `d`.
    fn end(&self, d: rp::Vector) -> rp::Vector {
        match self {
            Solid::Hull(h) => h.solid.local_support_point(d),
            Solid::Box(h) => h.copysign(d),
            Solid::Triangle(t) => t.local_support_point(d),
        }
    }

    fn faces(&self) -> usize {
        match self {
            Solid::Hull(h) => h.solid.faces().len(),
            _ => 6,
        }
    }

    /// `f` for every face: its normal, and how far along it the face is.
    /// Stops at the first that gives true.
    fn any_face(&self, mut f: impl FnMut(rp::Vector, f32) -> bool) -> bool {
        match self {
            Solid::Hull(h) => h.solid.faces().iter().any(|face| {
                let i = h.solid.vertices_adj_to_face()[face.first_vertex_or_edge as usize];
                f(face.normal, face.normal.dot(h.solid.points()[i as usize]))
            }),
            Solid::Box(h) => {
                (0..3).any(|k| {
                    let n = rp::Vector::AXES[k];
                    f(n, h[k]) || f(-n, h[k])
                })
            }
            // Both sides: a sheet has no front.
            Solid::Triangle(t) => t.normal().is_some_and(|n| {
                f(n, n.dot(t.a)) || f(-n, -n.dot(t.a))
            }),
        }
    }
}

impl Touch {
    /// The contacts of two solids, the second at `pos12` from the first.
    #[allow(clippy::too_many_arguments)]
    fn solids(pos12: &rp::Pose, s1: &dyn Shape, s2: &dyn Shape, a: &Solid<'_>, b: &Solid<'_>,
              limits: (Option<&dyn NormalConstraints>, Option<&dyn NormalConstraints>),
              prediction: f32, manifold: &mut Manifold) -> std::result::Result<(), Unsupported> {
        if manifold.try_update_contacts_eps(pos12, 1f32.to_radians().cos(), 1e-6) {
            return Ok(());
        }
        let (Some((f1, _)), Some((f2, _)), Some(m1), Some(m2)) =
            (s1.as_polygonal_feature_map(), s2.as_polygonal_feature_map(),
             s1.as_support_map(), s2.as_support_map()) else { return Err(Unsupported) };
        let pos21 = pos12.inverse();
        let last = manifold.local_n1.try_normalize();
        let old = std::mem::take(&mut manifold.points);

        // The gap along a direction of the first, negative when they overlap.
        let gap = |n: rp::Vector| {
            (pos12 * b.end(pos21.rotation * -n) - a.end(n)).dot(n)
        };
        let near = contact_support_map_support_map_with_params(
            pos12, m1, m2, prediction, &mut VoronoiSimplex::new(), last);
        let (points, towards) = match near {
            GJKResult::ClosestPoints(p, q, n) => (Some((p, q)), Some(n)),
            GJKResult::NoIntersection(n) => (None, Some(n)),
            _ => (None, None),
        };
        let towards = towards.and_then(|n| n.try_normalize());
        if let (None, Some(n)) = (points, towards) {
            if gap(n) > prediction {
                manifold.local_n1 = n;
                return Ok(());
            }
        }
        let mut best = (f32::NEG_INFINITY, rp::Vector::ZERO);
        // Of a solid of many faces, those that look that way: nearly, when
        // the gap is wide enough for the direction to be good.
        let wide = points.zip(towards).is_some_and(|((p, q), n)| (q - p).dot(n) > 1e-3);
        let cone = if wide { 0.99 } else { 0.9 };
        let many = a.faces().max(b.faces()) > MANY_FACES;
        let seen = |n: rp::Vector| {
            !many || [towards, last].into_iter().flatten().any(|d| n.dot(d) > cone)
        };
        let mut take = |g: f32, n: rp::Vector| {
            if g > best.0 {
                best = (g, n);
            }
            g > prediction
        };
        let clear = a.any_face(|n, at| {
            seen(n) && take((pos12 * b.end(pos21.rotation * -n)).dot(n) - at, n)
        }) || b.any_face(|n, at| {
            let m = pos12.rotation * -n;
            seen(m) && take((pos21 * a.end(m)).dot(n) - at, m)
        });
        if clear {
            manifold.local_n1 = best.1;
            return Ok(());
        }
        // What rounding may add to a gap, so that a face wins a tie.
        let slack = 1e-5 * (1.0 + pos12.translation.length());
        let mut edges = false;
        for n in [towards, last].into_iter().flatten() {
            let g = gap(n);
            if g > best.0 + if edges { 0.0 } else { slack } {
                best = (g, n);
                edges = true;
            }
        }
        let (dist, found) = best;
        manifold.local_n1 = found;
        if dist > prediction {
            return Ok(());
        }
        let (mut n1, mut n2) = (found, pos21.rotation * -found);
        if !limits.project_local_normals(pos12, &mut n1, &mut n2) {
            return Ok(());
        }
        let (p, q) = points.unwrap_or_else(|| {
            let q = pos12 * b.end(n2);
            (q - found * dist, q)
        });
        // Round the corner that reaches furthest, not the closest points:
        // those wander about, and a drum would wobble on for ever.
        let (mut one, mut two) = (PolygonalFeature::default(), PolygonalFeature::default());
        f1.local_support_feature_toward(n1, a.end(n1), &mut one);
        f2.local_support_feature_toward(n2, b.end(n2), &mut two);
        PolygonalFeature::contacts(pos12, &pos21, n1, n2, &one, &two, manifold, false);
        // The closest points too where only edges meet, or nothing else did.
        if n1 == found && (edges || manifold.points.is_empty()) {
            manifold.points.push(TrackedContact::new(
                p, pos21 * q, PackedFeatureId::UNKNOWN, PackedFeatureId::UNKNOWN,
                (q - p).dot(n1)));
        }
        // A normal turned by the mesh may measure depths along the whole of
        // the other solid: those are not depths.
        if limits.0.is_some() || limits.1.is_some() {
            manifold.points.retain(|c| dist >= 0.0 || c.dist >= 0.0 || c.dist >= dist * 5.0);
        }
        (manifold.local_n1, manifold.local_n2) = (n1, n2);
        manifold.match_contacts(&old);
        Ok(())
    }
}

impl PersistentQueryDispatcher<rp::ContactManifoldData, rp::ContactData> for Touch {
    fn contact_manifolds(&self, pos12: &rp::Pose, s1: &dyn Shape, s2: &dyn Shape,
                         prediction: f32, manifolds: &mut Vec<Manifold>,
                         workspace: &mut Option<ContactManifoldsWorkspace>)
        -> std::result::Result<(), Unsupported> {
        let hull = |s: &dyn Shape| s.as_shape::<Hull>().is_some();
        if !hull(s1) && !hull(s2) {
            return DefaultQueryDispatcher.contact_manifolds(
                pos12, s1, s2, prediction, manifolds, workspace);
        }
        if s1.as_trimesh().is_some() || s2.as_trimesh().is_some() {
            contact_manifolds_trimesh_shape_shapes(
                self, pos12, s1, s2, prediction, manifolds, workspace);
            return Ok(());
        }
        if manifolds.is_empty() {
            manifolds.push(Manifold::new());
        }
        self.contact_manifold_convex_convex(
            pos12, s1, s2, None, None, prediction, &mut manifolds[0])
    }

    fn contact_manifold_convex_convex(
        &self, pos12: &rp::Pose, s1: &dyn Shape, s2: &dyn Shape,
        limits1: Option<&dyn NormalConstraints>, limits2: Option<&dyn NormalConstraints>,
        prediction: f32, manifold: &mut Manifold) -> std::result::Result<(), Unsupported> {
        match (Solid::of(s1), Solid::of(s2)) {
            (Some(a), Some(b)) => {
                Self::solids(pos12, s1, s2, &a, &b, (limits1, limits2), prediction, manifold)
            }
            _ => DefaultQueryDispatcher.contact_manifold_convex_convex(
                pos12, s1, s2, limits1, limits2, prediction, manifold),
        }
    }
}

/// All but the contacts is Rapier's own.
impl QueryDispatcher for Touch {
    fn intersection_test(&self, pos12: &rp::Pose, a: &dyn Shape, b: &dyn Shape)
        -> std::result::Result<ShapeIntersection, Unsupported> {
        DefaultQueryDispatcher.intersection_test(pos12, a, b)
    }

    fn distance(&self, pos12: &rp::Pose, a: &dyn Shape, b: &dyn Shape)
        -> std::result::Result<ShapeDistance, Unsupported> {
        DefaultQueryDispatcher.distance(pos12, a, b)
    }

    fn contact(&self, pos12: &rp::Pose, a: &dyn Shape, b: &dyn Shape, prediction: f32)
        -> std::result::Result<Option<Contact>, Unsupported> {
        DefaultQueryDispatcher.contact(pos12, a, b, prediction)
    }

    fn closest_points(&self, pos12: &rp::Pose, a: &dyn Shape, b: &dyn Shape, reach: f32)
        -> std::result::Result<ClosestPoints, Unsupported> {
        DefaultQueryDispatcher.closest_points(pos12, a, b, reach)
    }

    fn cast_shapes(&self, pos12: &rp::Pose, v: rp::Vector, a: &dyn Shape, b: &dyn Shape,
                   options: ShapeCastOptions)
        -> std::result::Result<Option<ShapeCastHit>, Unsupported> {
        DefaultQueryDispatcher.cast_shapes(pos12, v, a, b, options)
    }

    fn cast_shapes_nonlinear(&self, m1: &NonlinearRigidMotion, a: &dyn Shape,
                             m2: &NonlinearRigidMotion, b: &dyn Shape, from: f32, to: f32,
                             stop: bool)
        -> std::result::Result<Option<ShapeCastHit>, Unsupported> {
        DefaultQueryDispatcher.cast_shapes_nonlinear(m1, a, m2, b, from, to, stop)
    }
}

// ---- The world ----------------------------------------------------------

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Kind {
    Dynamic,
    Kinematic,
    Fixed,
}

impl Kind {
    fn parse(s: &str) -> Result<Self> {
        match s {
            "dynamic" => Ok(Kind::Dynamic),
            "kinematic" => Ok(Kind::Kinematic),
            "fixed" => Ok(Kind::Fixed),
            _ => bad(format!(
                "kind must be \"dynamic\", \"kinematic\" or \"fixed\", not {s:?}")),
        }
    }
}

/// What every `add_*` takes besides its shape.
#[derive(Clone, Debug)]
pub struct Spec {
    pub matrix: Mat,
    pub density: f64,
    pub friction: f64,
    pub bounce: f64,
    pub kind: Kind,
    pub ccd: bool,
}

pub const IDENTITY: Mat =
    [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0], [0.0, 0.0, 0.0, 1.0]];

impl Default for Spec {
    fn default() -> Self {
        Self { matrix: IDENTITY, density: 1000.0, friction: 0.6, bounce: 0.0,
               kind: Kind::Dynamic, ccd: false }
    }
}

struct Slot {
    body: rp::RigidBodyHandle,
    /// One but for compounds.
    colliders: Vec<rp::ColliderHandle>,
    kind: Kind,
    /// The point of the body's own coordinates that Rapier's body sits on:
    /// zero but for hulls and meshes, whose points may be far from the
    /// origin they are given from.
    pivot: DVec3,
    /// Where a kinematic body goes during the next step.
    target: Option<rp::Pose>,
    /// Added, placed, woken or pushed since the last step.
    touched: bool,
    /// Asleep before the last step too: it has not moved since.
    still: bool,
}

struct Joint {
    handle: rp::ImpulseJointHandle,
    hinge: bool,
}

/// A contact that has begun, until it is reported.
struct Fresh {
    ids: (i64, i64),
    impulse: f64,
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct RayHit {
    pub distance: f64,
    pub id: i64,
    pub normal: DVec3,
}

/// Takes down the contacts that begin (true) and end while Rapier steps.
#[derive(Default)]
struct Began(Mutex<Vec<(rp::ColliderHandle, rp::ColliderHandle, bool)>>);

impl rp::EventHandler for Began {
    fn handle_collision_event(&self, _: &rp::RigidBodySet, _: &rp::ColliderSet,
                              event: rp::CollisionEvent, _: Option<&rp::ContactPair>) {
        let told = match event {
            rp::CollisionEvent::Started(a, b, _) => (a, b, true),
            rp::CollisionEvent::Stopped(a, b, _) => (a, b, false),
        };
        self.0.lock().unwrap_or_else(|e| e.into_inner()).push(told);
    }

    fn handle_contact_force_event(&self, _: f32, _: &rp::RigidBodySet, _: &rp::ColliderSet,
                                  _: &rp::ContactPair, _: f32) {}

    fn handle_soft_body_tear_event(&self, _: &rp::SoftBodySet, _: &rp::SoftBodyTearEvent) {}
}

pub struct World {
    sim: rp::PhysicsWorld,
    origin: DVec3,
    slots: HashMap<i64, Slot>,
    /// Bodies the engine let go of because their state stopped being
    /// finite, with the last pose they had.
    lost: HashMap<i64, Mat>,
    joints: HashMap<i64, Joint>,
    next: i64,
    /// The fixed body that joints to the world hang from.
    anchor: Option<rp::RigidBodyHandle>,
    /// Time handed in too short to simulate yet.
    clock: f64,
    began: Began,
    /// How many parts of a compound touch another body: one more foot down
    /// is no new contact.
    parts: HashMap<(i64, i64), usize>,
    /// Contacts not told yet: they begin a little before touching.
    fresh: Vec<Fresh>,
    contacts: Vec<(i64, i64, f64)>,
    /// Bodies added or placed since the last step: rays must see them.
    unseen: HashSet<i64>,
    /// Set once the engine has panicked: its state cannot be trusted.
    broken: Option<String>,
}

impl World {
    pub fn new(origin: [f64; 3], gravity: [f64; 3]) -> Result<Self> {
        let origin = finite3(origin, "origin")?;
        let gravity = finite3(gravity, "gravity")?;
        let mut sim = rp::PhysicsWorld::new();
        sim.gravity = vec3(gravity);
        sim.narrow_phase.set_query_dispatcher(Touch);
        let p = &mut sim.integration_parameters;
        p.dt = STEP as f32;
        p.num_solver_iterations = ITERATIONS;
        p.num_internal_pgs_iterations = PASSES;
        p.num_internal_stabilization_iterations = PASSES;
        p.normalized_prediction_distance = NEAR;
        p.contact_softness.natural_frequency = STIFFNESS;
        p.static_contact_softness.natural_frequency = STIFFNESS;
        Ok(Self {
            sim, origin, slots: HashMap::new(), lost: HashMap::new(), joints: HashMap::new(),
            next: 1, anchor: None, clock: 0.0, began: Began::default(), parts: HashMap::new(),
            fresh: Vec::new(), contacts: Vec::new(), unseen: HashSet::new(), broken: None,
        })
    }

    pub fn len(&self) -> usize {
        self.slots.len()
    }

    fn sound(&self) -> Result<()> {
        match &self.broken {
            Some(m) => Err(Error::Broken(m.clone())),
            None => Ok(()),
        }
    }

    /// `f` on this world; a panic in it leaves the world unusable.
    fn run<T>(&mut self, f: impl FnOnce(&mut Self) -> T) -> Result<T> {
        self.sound()?;
        let out = guarded(|| f(self));
        if let Err(Error::Broken(m)) = &out {
            self.broken = Some(m.clone());
        }
        out
    }

    fn slot(&self, id: i64) -> Result<&Slot> {
        self.slots.get(&id).ok_or_else(|| Error::Value(format!("there is no body {id}")))
    }

    fn slot_mut(&mut self, id: i64) -> Result<&mut Slot> {
        self.slots.get_mut(&id).ok_or_else(|| Error::Value(format!("there is no body {id}")))
    }

    fn new_id(&mut self) -> i64 {
        self.next += 1;
        self.next - 1
    }

    fn local(&self, p: DVec3) -> rp::Vector {
        vec3(p - self.origin)
    }

    /// Rapier's pose for a body given by its matrix.
    fn pose_in(&self, m: &Mat, pivot: DVec3) -> Result<rp::Pose> {
        let (q, t) = rigid(m)?;
        let q = q.as_quat().normalize();
        let at = turn(q) * pivot + t - self.origin;
        if at.abs().max_element() > REACH {
            return bad("the position is too far from the world's origin");
        }
        Ok(rp::Pose::from_parts(vec3(at), q))
    }

    fn pose_out(&self, pose: &rp::Pose, pivot: DVec3) -> Mat {
        let q = turn(pose.rotation);
        let r = DMat3::from_quat(q);
        let t = pose.translation.as_dvec3() + self.origin - q * pivot;
        [[r.x_axis.x, r.y_axis.x, r.z_axis.x, t.x],
         [r.x_axis.y, r.y_axis.y, r.z_axis.y, t.y],
         [r.x_axis.z, r.y_axis.z, r.z_axis.z, t.z],
         [0.0, 0.0, 0.0, 1.0]]
    }

    // ---- Adding and removing --------------------------------------------

    fn add(&mut self, shape: rp::SharedShape, spec: &Spec, pivot: DVec3, round: bool)
        -> Result<i64> {
        self.add_parts(vec![(rp::Vector::ZERO, shape)], spec, pivot, round)
    }

    /// `parts`: each shape and where it is from `pivot`.
    fn add_parts(&mut self, parts: Vec<(rp::Vector, rp::SharedShape)>, spec: &Spec,
                 pivot: DVec3, round: bool) -> Result<i64> {
        let calm = self.calm();
        if !(spec.friction.is_finite() && spec.friction >= 0.0) {
            return bad("friction must be a finite number, zero or more");
        }
        if !(0.0..=1.0).contains(&spec.bounce) {
            return bad("bounce must be between 0 and 1");
        }
        let density = size(spec.density, "density")?;
        let pose = self.pose_in(&spec.matrix, pivot)?;
        let id = self.next;
        let body = match spec.kind {
            Kind::Dynamic => rp::RigidBodyBuilder::dynamic(),
            Kind::Kinematic => rp::RigidBodyBuilder::kinematic_position_based(),
            Kind::Fixed => rp::RigidBodyBuilder::fixed(),
        }
        .pose(pose)
        .ccd_enabled(spec.ccd)
        .angular_damping(if round { ROLLING_LOSS } else { 0.0 })
        .user_data(id as u128);
        // A bouncing ball bounces on any floor: the livelier of the two.
        let colliders: Vec<_> = parts.into_iter().map(|(at, shape)| {
            rp::ColliderBuilder::new(shape)
                .translation(at)
                .density(density)
                .friction(spec.friction as f32)
                .restitution(spec.bounce as f32)
                .restitution_combine_rule(rp::CoefficientCombineRule::Max)
                .active_events(if spec.kind == Kind::Fixed {
                    rp::ActiveEvents::empty()
                } else {
                    rp::ActiveEvents::COLLISION_EVENTS
                })
                .user_data(id as u128)
        }).collect();
        let (handle, colliders, mass) = self.run(|w| {
            let b = w.sim.insert_body(body);
            let c: Vec<_> = colliders.into_iter()
                .map(|c| w.sim.insert_collider(c, Some(b))).collect();
            // Else the body has no mass until the next step, and a push
            // before it would be lost.
            let rest = w.sim.bodies[b].activation_mut();
            rest.normalized_linear_threshold = calm;
            rest.time_until_sleep = CALM_FOR;
            w.sim.bodies[b].recompute_mass_properties_from_colliders(&w.sim.colliders);
            (b, c, w.sim.bodies[b].mass())
        })?;
        if spec.kind == Kind::Dynamic && !(mass.is_finite() && mass > 0.0) {
            self.run(|w| w.sim.remove_body(handle))?;
            return bad("the body has no mass: it is too small, too thin or too large");
        }
        self.slots.insert(id, Slot { body: handle, colliders, kind: spec.kind, pivot,
                                     target: None, touched: true, still: false });
        self.unseen.insert(id);
        Ok(self.new_id())
    }

    /// `triangles`: nine numbers each, world coordinates.
    pub fn add_static(&mut self, triangles: &[f64], friction: f64, bounce: f64) -> Result<i64> {
        self.sound()?;
        let origin = self.origin;
        let shape = guarded(|| mesh(triangles, origin))??;
        let spec = Spec { friction, bounce, kind: Kind::Fixed, ..Spec::default() };
        self.add(shape, &spec, origin, false)
    }

    pub fn add_box(&mut self, full: [f64; 3], spec: &Spec) -> Result<i64> {
        let h = [size(full[0] / 2.0, "size")?, size(full[1] / 2.0, "size")?,
                 size(full[2] / 2.0, "size")?];
        self.add(rp::SharedShape::cuboid(h[0], h[1], h[2]), spec, DVec3::ZERO, false)
    }

    pub fn add_ball(&mut self, radius: f64, spec: &Spec) -> Result<i64> {
        self.add(rp::SharedShape::ball(size(radius, "radius")?), spec, DVec3::ZERO, true)
    }

    pub fn add_capsule(&mut self, radius: f64, height: f64, spec: &Spec) -> Result<i64> {
        let r = size(radius, "radius")?;
        size(height, "height")?;
        let half = height / 2.0 - radius;
        if half < -1e-9 * radius {
            return bad("height must be at least twice the radius (it is the total height)");
        }
        // No cylinder between its two ends: a ball.
        let shape = if half as f32 > 0.0 {
            rp::SharedShape::capsule_z(half as f32, r)
        } else {
            rp::SharedShape::ball(r)
        };
        self.add(shape, spec, DVec3::ZERO, true)
    }

    pub fn add_cylinder(&mut self, radius: f64, height: f64, spec: &Spec) -> Result<i64> {
        let r = size(radius, "radius")?;
        let h = size(height / 2.0, "height")?;
        // A prism, just wide enough to have the cylinder's volume. Rapier's
        // own cylinder, lying on level ground, rolls by itself for ever (at
        // 0.3 m/s one of 0.3 m radius), and some went through a sheet.
        let n = CYLINDER_SIDES;
        let part = std::f32::consts::TAU / n as f32;
        let r = r * (part / part.sin()).sqrt();
        let rim: Vec<rp::Vector> = (0..n).flat_map(|i| {
            let (s, c) = ((i as f32 + 0.5) * part).sin_cos();
            [rp::Vector::new(r * c, r * s, -h), rp::Vector::new(r * c, r * s, h)]
        }).collect();
        let shape = Hull::shape(&rim)
            .ok_or_else(|| Error::Value("the cylinder is too thin or too flat".into()))?;
        self.add(shape, spec, DVec3::ZERO, true)
    }

    /// `points`: three numbers each, in the body's own coordinates.
    pub fn add_hull(&mut self, points: &[f64], spec: &Spec) -> Result<i64> {
        let cloud = Cloud::new(points)?;
        self.add(cloud.hull()?, spec, cloud.middle(), false)
    }

    /// One body of several convex parts, each like `add_hull`'s points.
    pub fn add_compound(&mut self, parts: &[Vec<f64>], spec: &Spec) -> Result<i64> {
        if parts.is_empty() || parts.len() > MOST_PARTS {
            return bad(format!("parts must be 1 to {MOST_PARTS} arrays of points"));
        }
        let clouds = parts.iter().enumerate()
            .map(|(i, p)| Cloud::new(p).map_err(|e| of_part(i, e)))
            .collect::<Result<Vec<_>>>()?;
        let lo = clouds.iter().fold(DVec3::INFINITY, |a, c| a.min(c.lo));
        let hi = clouds.iter().fold(DVec3::NEG_INFINITY, |a, c| a.max(c.hi));
        if (hi - lo).max_element() > REACH {
            return bad("the parts are too far apart");
        }
        let pivot = (lo + hi) / 2.0;
        let shapes = clouds.iter().enumerate().map(|(i, c)| {
            let shape = match c.as_box() {
                Some(h) => rp::SharedShape::cuboid(h.x, h.y, h.z),
                None => c.hull().map_err(|e| of_part(i, e))?,
            };
            Ok((vec3(c.middle() - pivot), shape))
        }).collect::<Result<Vec<_>>>()?;
        self.add_parts(shapes, spec, pivot, false)
    }

    pub fn remove(&mut self, id: i64) -> Result<()> {
        if self.lost.remove(&id).is_some() {
            return Ok(());
        }
        let handle = self.slot(id)?.body;
        self.run(|w| w.take_out(handle))?;
        self.forget(id);
        Ok(())
    }

    /// Removes a body from Rapier; those its joints held rest as if it had
    /// never been there.
    fn take_out(&mut self, handle: rp::RigidBodyHandle) {
        let held: Vec<_> = self.sim.impulse_joints_with(handle)
            .map(|(a, b, ..)| if a == handle { b } else { a }).collect();
        self.sim.remove_body(handle);
        self.set_rest(&held);
    }

    /// The threshold of a body no motor turns. Where nothing weighs nothing
    /// comes to rest: what floats slowly goes on.
    fn calm(&self) -> f32 {
        if self.sim.gravity == rp::Vector::ZERO { -1.0 } else { CALM }
    }

    /// Drops a body Rapier no longer has, and its joints.
    fn forget(&mut self, id: i64) {
        self.slots.remove(&id);
        self.unseen.remove(&id);
        self.parts.retain(|&(a, b), _| a != id && b != id);
        let sim = &self.sim;
        self.joints.retain(|_, j| sim.impulse_joints.contains(j.handle));
    }

    // ---- One body -------------------------------------------------------

    pub fn set_pose(&mut self, id: i64, m: &Mat) -> Result<()> {
        let pose = self.pose_in(m, self.slot(id)?.pivot)?;
        let s = self.slot_mut(id)?;
        s.touched = true;
        if s.kind == Kind::Kinematic {
            s.target = Some(pose);
            let h = s.body;
            return self.run(|w| {
                let b = &mut w.sim.bodies[h];
                b.set_body_type(rp::RigidBodyType::KinematicPositionBased, true);
            });
        }
        let h = s.body;
        self.unseen.insert(id);
        self.run(|w| w.sim.bodies[h].set_position(pose, true))
    }

    pub fn velocity(&self, id: i64) -> Result<[f64; 6]> {
        self.sound()?;
        let b = &self.sim.bodies[self.slot(id)?.body];
        let (v, w) = (b.linvel(), b.angvel());
        Ok([v.x as f64, v.y as f64, v.z as f64, w.x as f64, w.y as f64, w.z as f64])
    }

    /// A None keeps what it has.
    pub fn set_velocity(&mut self, id: i64, linear: Option<[f64; 3]>,
                        angular: Option<[f64; 3]>) -> Result<()> {
        let v = linear.map(|a| finite3(a, "linear")).transpose()?.map(vec3);
        let w = angular.map(|a| finite3(a, "angular")).transpose()?.map(vec3);
        let s = self.slot_mut(id)?;
        s.touched = true;
        let target = s.target.take();
        let (h, kind) = (s.body, s.kind);
        self.run(|me| {
            let b = &mut me.sim.bodies[h];
            if kind == Kind::Kinematic {
                // Carried by its speed until it is placed again, from where
                // it was last placed; the speed that took it there is spent.
                if b.body_type() != rp::RigidBodyType::KinematicVelocityBased {
                    if let Some(pose) = target {
                        b.set_position(pose, true);
                    }
                    b.set_body_type(rp::RigidBodyType::KinematicVelocityBased, true);
                    b.set_linvel(rp::Vector::ZERO, true);
                    b.set_angvel(rp::Vector::ZERO, true);
                }
            }
            if let Some(v) = v {
                b.set_linvel(v, true);
            }
            if let Some(w) = w {
                b.set_angvel(w, true);
            }
        })
    }

    pub fn push(&mut self, id: i64, impulse: [f64; 3], at: Option<[f64; 3]>) -> Result<()> {
        let j = vec3(finite3(impulse, "impulse")?);
        let at = at.map(|p| finite3(p, "at")).transpose()?.map(|p| self.local(p));
        let s = self.slot_mut(id)?;
        s.touched = true;
        let h = s.body;
        self.run(|w| {
            let b = &mut w.sim.bodies[h];
            match at {
                Some(p) => b.apply_impulse_at_point(j, p, true),
                None => b.apply_impulse(j, true),
            }
        })
    }

    pub fn blast(&mut self, centre: [f64; 3], radius: f64, speed: f64) -> Result<usize> {
        let c = self.local(finite3(centre, "centre")?);
        let radius = size(radius, "radius")?;
        if !speed.is_finite() {
            return bad("speed must be a finite number");
        }
        let up = -self.sim.gravity.normalize_or(-rp::Vector::Z);
        self.run(|w| {
            let mut hit = 0;
            for s in w.slots.values_mut().filter(|s| s.kind == Kind::Dynamic) {
                let away = w.sim.bodies.get(s.body).map(|b| b.center_of_mass() - c);
                let Some(away) = away.filter(|a| a.length() <= radius) else { continue };
                let far = away.length();
                let gain = away.normalize_or(up) * (speed as f32 * (1.0 - far / radius));
                let b = &mut w.sim.bodies[s.body];
                b.set_linvel(b.linvel() + gain, true);
                b.wake_up(true);
                s.touched = true;
                hit += 1;
            }
            hit
        })
    }

    pub fn mass(&self, id: i64) -> Result<f64> {
        self.sound()?;
        let s = self.slot(id)?;
        Ok(match s.kind {
            Kind::Dynamic => self.sim.bodies[s.body].mass() as f64,
            _ => f64::INFINITY,
        })
    }

    pub fn wake(&mut self, id: i64) -> Result<()> {
        let h = self.slot(id)?.body;
        self.run(|w| w.sim.wake_up(h, true))
    }

    /// True for a body at rest whose pose is the one of the step before.
    pub fn sleeping(&self, id: i64) -> Result<bool> {
        if self.lost.contains_key(&id) {
            return Ok(true);
        }
        self.sound()?;
        let s = self.slot(id)?;
        Ok(s.still && !s.touched && self.resting(s))
    }

    fn resting(&self, s: &Slot) -> bool {
        s.kind == Kind::Fixed || self.sim.bodies[s.body].is_sleeping()
    }

    pub fn pose(&self, id: i64) -> Result<Mat> {
        if let Some(m) = self.lost.get(&id) {
            return Ok(*m);
        }
        let s = self.slot(id)?;
        match self.sim.bodies.get(s.body) {
            Some(b) => Ok(self.pose_out(b.position(), s.pivot)),
            None => bad(format!("there is no body {id}")),
        }
    }

    // ---- Joints ---------------------------------------------------------

    /// The handle and pose of one end of a joint: a body, or the world.
    fn end(&mut self, id: Option<i64>) -> Result<(rp::RigidBodyHandle, rp::Pose)> {
        match id {
            Some(id) => {
                self.sound()?;
                let h = self.slot(id)?.body;
                Ok((h, *self.sim.bodies[h].position()))
            }
            None => {
                let h = match self.anchor {
                    Some(h) => h,
                    None => self.run(|w| w.sim.insert_body(rp::RigidBodyBuilder::fixed()))?,
                };
                self.anchor = Some(h);
                Ok((h, rp::Pose::IDENTITY))
            }
        }
    }

    fn join(&mut self, a: Option<i64>, b: Option<i64>, locked: rp::JointAxesMask,
            frame: Option<rp::Pose>, hinge: bool) -> Result<i64> {
        if a == b {
            return bad("a joint needs two different bodies");
        }
        // Checked before the world's own body is made for a None.
        for id in [a, b].into_iter().flatten() {
            self.slot(id)?;
        }
        let (ha, pa) = self.end(a)?;
        let (hb, pb) = self.end(b)?;
        let frame = frame.unwrap_or(if b.is_some() { pb } else { pa });
        let joint = rp::GenericJointBuilder::new(locked)
            .local_frame1(pa.inv_mul(&frame))
            .local_frame2(pb.inv_mul(&frame))
            .contacts_enabled(false)
            .build();
        let handle = self.run(|w| w.sim.insert_impulse_joint(ha, hb, joint))?;
        for id in [a, b].into_iter().flatten() {
            self.slot_mut(id)?.touched = true;
        }
        let id = self.new_id();
        self.joints.insert(id, Joint { handle, hinge });
        Ok(id)
    }

    pub fn hinge(&mut self, a: Option<i64>, b: Option<i64>, point: [f64; 3], axis: [f64; 3],
                 limits: Option<(f64, f64)>, motor: Option<(f64, f64)>) -> Result<i64> {
        let p = self.local(finite3(point, "point")?);
        let axis = finite3(axis, "axis")?.try_normalize()
            .ok_or_else(|| Error::Value("axis must not be zero".into()))?;
        if let Some((lo, hi)) = limits {
            if !(lo.is_finite() && hi.is_finite() && lo <= hi) {
                return bad("limits must be two finite angles in radians, the lower first");
            }
        }
        if let Some((speed, torque)) = motor {
            check_motor(speed, torque)?;
        }
        let along = rp::Rotation::from_rotation_arc(rp::Vector::X, vec3(axis).normalize());
        // Rapier measures how its second body turns against its first.
        let id = self.join(b, a, rp::JointAxesMask::LOCKED_REVOLUTE_AXES,
                           Some(rp::Pose::from_parts(p, along)), true)?;
        let handle = self.joints[&id].handle;
        if let (Some((lo, hi)), Some(j)) =
            (limits, self.sim.impulse_joints.get_mut(handle, true)) {
            j.data.set_limits(rp::JointAxis::AngX, [lo as f32, hi as f32]);
        }
        if let Some((speed, torque)) = motor {
            self.set_motor(id, speed, torque)?;
        }
        Ok(id)
    }

    pub fn ball_joint(&mut self, a: Option<i64>, b: Option<i64>, point: [f64; 3]) -> Result<i64> {
        let p = self.local(finite3(point, "point")?);
        self.join(a, b, rp::JointAxesMask::LOCKED_SPHERICAL_AXES,
                  Some(rp::Pose::from_translation(p)), false)
    }

    pub fn weld(&mut self, a: Option<i64>, b: Option<i64>) -> Result<i64> {
        self.join(a, b, rp::JointAxesMask::LOCKED_FIXED_AXES, None, false)
    }

    pub fn set_motor(&mut self, id: i64, speed: f64, torque: f64) -> Result<()> {
        check_motor(speed, torque)?;
        self.sound()?;
        let Some(j) = self.joints.get(&id) else {
            return bad(format!("there is no joint {id}"));
        };
        if !j.hinge {
            return bad("only a hinge has a motor");
        }
        let Some(j) = self.sim.impulse_joints.get_mut(j.handle, true) else {
            return bad(format!("there is no joint {id}"));
        };
        // Damping high enough that only the torque limits the motor.
        let x = rp::JointAxis::AngX;
        j.data.set_motor_velocity(x, speed as f32, 1e5);
        j.data.set_motor_max_force(x, torque as f32);
        let ends = [j.body1(), j.body2()];
        self.set_rest(&ends);
        Ok(())
    }

    /// Lets these bodies fall asleep unless a motor is turning them: a slow
    /// one would stop for good.
    fn set_rest(&mut self, bodies: &[rp::RigidBodyHandle]) {
        let calm = self.calm();
        for &h in bodies {
            let driven = self.sim.impulse_joints_with(h).any(|(_, _, _, j)| {
                j.data.motor(rp::JointAxis::AngX)
                    .is_some_and(|m| m.target_vel != 0.0 && m.max_force > 0.0)
            });
            if let Some(b) = self.sim.bodies.get_mut(h) {
                b.activation_mut().normalized_linear_threshold = if driven { -1.0 } else { calm };
            }
        }
    }

    pub fn remove_joint(&mut self, id: i64) -> Result<()> {
        match self.joints.remove(&id) {
            Some(j) => self.run(|w| {
                let ends = w.sim.impulse_joints.get(j.handle).map(|j| [j.body1(), j.body2()]);
                w.sim.remove_impulse_joint(j.handle);
                w.set_rest(ends.as_ref().map_or(&[], |e| &e[..]));
            }),
            None if id > 0 && id < self.next && !self.slots.contains_key(&id) => Ok(()),
            None => bad(format!("there is no joint {id}")),
        }
    }

    // ---- Rays -----------------------------------------------------------

    /// Lets rays see what has been added or placed since the last step.
    fn refresh(&mut self) {
        if self.unseen.is_empty() {
            return;
        }
        let sim = &mut self.sim;
        sim.bodies.propagate_modified_body_positions_to_colliders(&mut sim.colliders);
        for id in self.unseen.drain() {
            let Some(s) = self.slots.get(&id) else { continue };
            for &h in &s.colliders {
                if let Some(c) = sim.colliders.get(h) {
                    sim.broad_phase.set_aabb(&sim.integration_parameters, h, c.compute_aabb());
                }
            }
        }
    }

    pub fn ray(&mut self, from: [f64; 3], direction: [f64; 3], reach: f64, skip: &HashSet<i64>)
        -> Result<Option<RayHit>> {
        let from = self.local(finite3(from, "origin")?);
        let d = finite3(direction, "direction")?.try_normalize()
            .ok_or_else(|| Error::Value("direction must not be zero".into()))?;
        if reach.is_nan() || reach < 0.0 {
            return bad("reach must be zero or more");
        }
        let dir = vec3(d);
        self.run(|w| {
            w.refresh();
            let keep = |_: rp::ColliderHandle, c: &rp::Collider| {
                !skip.contains(&(c.user_data as i64))
            };
            let filter = rp::QueryFilter::new().predicate(&keep);
            let ray = rp::Ray::new(from, dir);
            let (handle, hit) = w.sim.cast_ray_and_get_normal(
                &ray, reach.min(f32::MAX as f64) as f32, true, filter)?;
            // Towards the ray whatever the triangle's winding; from inside a
            // solid the distance is zero and there is no normal to give.
            let n = hit.normal.as_dvec3().normalize_or(-d);
            let n = if hit.time_of_impact <= 0.0 || n.dot(d) > 0.0 {
                if hit.time_of_impact <= 0.0 { -d } else { -n }
            } else {
                n
            };
            Some(RayHit { distance: hit.time_of_impact as f64,
                          id: w.sim.colliders[handle].user_data as i64, normal: n })
        })
    }

    // ---- Time -----------------------------------------------------------

    pub fn step(&mut self, dt: f64) -> Result<usize> {
        if !dt.is_finite() {
            return bad("dt must be a finite number of seconds");
        }
        self.sound()?;
        self.contacts.clear();
        if dt <= 0.0 {
            return Ok(0);
        }
        self.clock += dt;
        if self.clock < SHORTEST {
            return Ok(0);
        }
        let dt = std::mem::take(&mut self.clock);
        let n = ((dt / STEP - 0.25).ceil() as usize).clamp(1, MAX_STEPS);
        let h = (dt / n as f64).min(LONGEST);
        self.run(|w| w.advance(n, h))?;
        Ok(n)
    }

    /// `n` steps of `h` seconds.
    fn advance(&mut self, n: usize, h: f64) {
        self.sim.integration_parameters.dt = h as f32;
        let sim = &self.sim;
        for s in self.slots.values_mut() {
            let resting = s.kind == Kind::Fixed || sim.bodies[s.body].is_sleeping();
            s.still = resting && !s.touched;
            s.touched = false;
        }
        // Kinematic bodies go to their place evenly through the call.
        let going: Vec<(rp::RigidBodyHandle, rp::Pose, rp::Pose)> = self.slots.values_mut()
            .filter_map(|s| s.target.take().map(|t| (s.body, *sim.bodies[s.body].position(), t)))
            .collect();
        let mut fresh = std::mem::take(&mut self.fresh);
        for k in 1..=n {
            for (h, from, to) in &going {
                let next = if k == n { *to } else { from.lerp(to, k as f32 / n as f32) };
                self.sim.bodies[*h].set_next_kinematic_position(next);
            }
            let before = self.centres();
            self.sim.step_with_events(&(), &self.began);
            self.hold_back(&before);
            self.unseen.clear();
            let began = std::mem::take(
                self.began.0.get_mut().unwrap_or_else(|e| e.into_inner()));
            // Those of compounds that touched before this step.
            let mut touching = HashSet::new();
            for (a, b, on) in began {
                let id = |h| self.sim.colliders.get(h).map(|c| c.user_data as i64);
                let (Some(x), Some(y)) = (id(a), id(b)) else { continue };
                let ids = (x.min(y), x.max(y));
                let many = |i| self.slots.get(&i).is_some_and(|s| s.colliders.len() > 1);
                if many(x) || many(y) {
                    let n = self.parts.entry(ids).or_default();
                    if *n > 0 {
                        touching.insert(ids);
                    }
                    *n = if on { *n + 1 } else { n.saturating_sub(1) };
                }
                if on && !touching.contains(&ids) && !fresh.iter().any(|f| f.ids == ids) {
                    fresh.push(Fresh { ids, impulse: 0.0 });
                }
            }
            self.parts.retain(|_, n| *n > 0);
            fresh.retain_mut(|f| {
                let now = self.pressing(f.ids);
                f.impulse = f.impulse.max(now.unwrap_or(0.0));
                // Gone by without touching: no contact after all.
                now.is_some() || f.impulse > 0.0
            });
            self.drop_lost();
        }
        let told = |f: &Fresh| f.impulse > 0.0;
        self.contacts.extend(fresh.iter().filter(|f| told(f))
            .map(|f| (f.ids.0, f.ids.1, f.impulse)));
        fresh.retain(|f| !told(f));
        self.fresh = fresh;
    }

    /// The impulse between two bodies in the last step, or None if apart.
    fn pressing(&self, ids: (i64, i64)) -> Option<f64> {
        let (a, b) = (self.slots.get(&ids.0)?, self.slots.get(&ids.1)?);
        let live = |p: &&rp::ContactPair| p.has_any_active_contact();
        if let ([a], [b]) = (&a.colliders[..], &b.colliders[..]) {
            return self.sim.contact_pair(*a, *b).filter(live)
                .map(|p| p.total_impulse_magnitude() as f64);
        }
        // From the one with parts: a mesh may touch a thousand others.
        let (a, b) = if a.colliders.len() > 1 { (a, b) } else { (b, a) };
        let other = |h| self.sim.colliders.get(h).and_then(|c| c.parent()) == Some(b.body);
        a.colliders.iter()
            .flat_map(|h| self.sim.contact_pairs_with(*h))
            .filter(live).filter(|p| other(p.collider1) || other(p.collider2))
            .map(|p| p.total_impulse_magnitude() as f64)
            .reduce(|x, y| x + y)
    }

    /// The dynamic bodies, pose and centre of mass; asleep too, for a step
    /// may wake them.
    fn centres(&self) -> Vec<(rp::RigidBodyHandle, rp::Pose, rp::Vector)> {
        self.slots.values().filter(|s| s.kind == Kind::Dynamic).map(|s| {
            let b = &self.sim.bodies[s.body];
            (s.body, *b.position(), b.center_of_mass())
        }).collect()
    }

    /// Puts back every body whose centre of mass has just gone through
    /// something fixed. The sweep and the contacts stop nearly all of them;
    /// now and then a contact of a hull against a triangle comes out wrong,
    /// and nothing else would keep that body on its side of a sheet.
    fn hold_back(&mut self, before: &[(rp::RigidBodyHandle, rp::Pose, rp::Vector)]) {
        let sim = &self.sim;
        let query = sim.query_pipeline_with_filter(rp::QueryFilter::only_fixed());
        let through: Vec<_> = before.iter().filter_map(|&(h, pose, from)| {
            let way = sim.bodies.get(h)?.center_of_mass() - from;
            if !way.is_finite() || way == rp::Vector::ZERO {
                return None;
            }
            // A little further: one left right on the sheet would next be
            // taken for one that began there.
            let far = 1.0 + THROUGH / way.length();
            let (c, hit) = query.cast_ray_and_get_normal(&rp::Ray::new(from, way), far, true)?;
            // Zero: it was inside a solid, or on the sheet, to begin with.
            if hit.time_of_impact <= 0.0 || self.apart(h, sim.colliders[c].parent()) {
                return None;
            }
            let n = hit.normal;
            Some((h, pose, if n.dot(way) > 0.0 { -n } else { n }))
        }).collect();
        for (h, pose, n) in through {
            let b = &mut self.sim.bodies[h];
            b.set_position(pose, true);
            b.set_linvel(b.linvel() - n * b.linvel().dot(n).min(0.0), true);
        }
    }

    /// Do these two have a joint that lets one through the other?
    fn apart(&self, a: rp::RigidBodyHandle, b: Option<rp::RigidBodyHandle>) -> bool {
        self.sim.impulse_joints_with(a).any(|(x, y, _, j)| {
            !j.data.contacts_enabled() && (Some(x) == b || Some(y) == b)
        })
    }

    /// Takes out the bodies Rapier has just set aside for having a state
    /// that is no longer finite; their pose is the last finite one.
    fn drop_lost(&mut self) {
        let gone: Vec<rp::RigidBodyHandle> = self.sim.quarantine().bodies().to_vec();
        for h in gone {
            let Some(b) = self.sim.bodies.get(h) else { continue };
            let id = b.user_data as i64;
            let pose = *b.position();
            let Some(pivot) = self.slots.get(&id).map(|s| s.pivot) else { continue };
            let m = self.pose_out(&pose, pivot);
            self.take_out(h);
            self.forget(id);
            self.lost.insert(id, m);
        }
    }

    pub fn contacts(&self) -> &[(i64, i64, f64)] {
        &self.contacts
    }
}

fn check_motor(speed: f64, torque: f64) -> Result<()> {
    if speed.is_finite() && torque.is_finite() && torque >= 0.0 {
        Ok(())
    } else {
        bad("a motor is a finite speed (rad/s) and a torque of zero or more (N·m)")
    }
}

/// The points of a convex solid, checked, and the box around them.
struct Cloud {
    points: Vec<DVec3>,
    lo: DVec3,
    hi: DVec3,
}

fn flat() -> Error {
    Error::Value("points must be four or more and not all in one plane".into())
}

/// `e`, saying which part of a compound it is about.
fn of_part(i: usize, e: Error) -> Error {
    match e {
        Error::Value(m) => Error::Value(format!("parts[{i}]: {m}")),
        e => e,
    }
}

impl Cloud {
    fn new(points: &[f64]) -> Result<Self> {
        if points.iter().any(|x| !x.is_finite()) {
            return bad("points must be finite numbers");
        }
        let points: Vec<DVec3> = points.as_chunks::<3>().0.iter().map(|c| DVec3::from_array(*c))
            .collect();
        if points.len() < 4 {
            return Err(flat());
        }
        let lo = points.iter().fold(DVec3::INFINITY, |a, b| a.min(*b));
        let hi = points.iter().fold(DVec3::NEG_INFINITY, |a, b| a.max(*b));
        let me = Self { points, lo, hi };
        if (hi - lo).max_element() > REACH {
            return bad("points are too far apart");
        }
        if thickness(&me.points, me.middle()) <= 1e-6 * (hi - lo).max_element() {
            return Err(flat());
        }
        Ok(me)
    }

    fn middle(&self) -> DVec3 {
        (self.lo + self.hi) / 2.0
    }

    /// Half the sizes, when the points are the eight corners of a box along
    /// the axes.
    fn as_box(&self) -> Option<rp::Vector> {
        let mut seen = 0u8;
        for p in &self.points {
            let (low, high) = (p.cmpeq(self.lo), p.cmpeq(self.hi));
            if !(low | high).all() {
                return None;
            }
            seen |= 1 << high.bitmask();
        }
        let half = vec3((self.hi - self.lo) / 2.0);
        (seen == u8::MAX && half.min_element() > 0.0).then_some(half)
    }

    /// Their hull, around `middle`.
    fn hull(&self) -> Result<rp::SharedShape> {
        let local: Vec<rp::Vector> = self.points.iter().map(|q| vec3(*q - self.middle()))
            .collect();
        Hull::shape(&local).ok_or_else(flat)
    }
}

/// How far `points` reach from their best plane, roughly: zero if flat.
fn thickness(points: &[DVec3], centre: DVec3) -> f64 {
    let far = |f: &dyn Fn(DVec3) -> f64| {
        points.iter().map(|p| (f(*p - centre), *p - centre))
            .fold((-1.0, DVec3::ZERO), |a, b| if b.0 > a.0 { b } else { a }).1
    };
    let a = far(&|p| p.length_squared());
    let Some(u) = a.try_normalize() else { return 0.0 };
    let b = far(&|p| (p - u * p.dot(u)).length_squared());
    let Some(v) = (b - u * b.dot(u)).try_normalize() else { return 0.0 };
    let n = u.cross(v);
    let (lo, hi) = points.iter().map(|p| (*p - centre).dot(n))
        .fold((f64::INFINITY, f64::NEG_INFINITY), |(l, h), x| (l.min(x), h.max(x)));
    hi - lo
}

/// The two-sided collision mesh of `triangles`, around `origin`.
fn mesh(triangles: &[f64], origin: DVec3) -> Result<rp::SharedShape> {
    let corners: Vec<[rp::Vector; 3]> = triangles.as_chunks::<9>().0.par_iter()
        .with_min_len(4096)
        .filter_map(|t| {
            let p = [0, 3, 6].map(|i| DVec3::new(t[i], t[i + 1], t[i + 2]) - origin);
            // NaN fails the comparison too.
            if !p.iter().all(|q| q.abs().max_element() <= REACH && q.is_finite()) {
                return None;
            }
            // + 0.0: -0.0 and 0.0 are one corner.
            let p = p.map(|q| vec3(q) + rp::Vector::ZERO);
            let d = p.map(|q| q.as_dvec3());
            let (e, f, g) = (d[1] - d[0], d[2] - d[0], d[2] - d[1]);
            let longest = e.length().max(f.length()).max(g.length());
            // One thinner than single precision can tell there has a normal
            // made of noise.
            let reach = d.iter().map(|q| q.abs().max_element()).fold(0.0, f64::max);
            let thin = (reach * 4.0 * f32::EPSILON as f64).max(1e-6);
            (e.cross(f).length() > thin * longest).then_some(p)
        })
        .collect();
    if corners.is_empty() {
        return bad("triangles has no usable triangle");
    }
    if corners.len() > u32::MAX as usize / 3 {
        return bad("triangles has too many triangles");
    }
    let index: Vec<[u32; 3]> =
        (0..corners.len() as u32).map(|i| [3 * i, 3 * i + 1, 3 * i + 2]).collect();
    rp::SharedShape::trimesh_with_flags(corners.into_flattened(), index,
                                        rp::TriMeshFlags::FIX_INTERNAL_EDGES_TWO_SIDED)
        .map_err(|e| Error::Value(format!("triangles make no mesh: {e}")))
}

// ---- Python -------------------------------------------------------------

type Doubles<'py> = PyArrayLikeDyn<'py, f64, AllowTypeChange>;

fn doubles(a: &Doubles<'_>) -> Vec<f64> {
    match a.as_slice() {
        Ok(s) if a.is_c_contiguous() => s.to_vec(),
        _ => a.as_array().iter().copied().collect(),
    }
}

fn three(a: &Doubles<'_>, what: &str) -> Result<[f64; 3]> {
    match doubles(a)[..] {
        [x, y, z] if a.shape() == [3] => Ok([x, y, z]),
        _ => bad(format!("{what} must be three numbers")),
    }
}

fn matrix4(a: &Doubles<'_>) -> Result<Mat> {
    if a.shape() != [4, 4] {
        return bad("matrix must be 4x4");
    }
    let v = doubles(a);
    Ok(std::array::from_fn(|i| std::array::from_fn(|j| v[4 * i + j])))
}

/// Body ids, as an int64 array or any sequence of ints.
fn ids_of(o: &Bound<'_, PyAny>) -> PyResult<Vec<i64>> {
    if let Ok(a) = o.extract::<PyReadonlyArray1<'_, i64>>() {
        return Ok(a.as_array().iter().copied().collect());
    }
    o.try_iter()?.map(|x| x?.extract::<i64>()).collect()
}

/// Rigid bodies that fall, collide, rest and hang from joints, among the
/// fixed triangles of a model. World coordinates, metres, seconds,
/// kilograms, Z up; ``origin`` is a point near the action (single precision
/// is kept around it). Bodies, meshes included, and joints are positive ints
/// never used twice; a wrong one is a ``ValueError``. Used from a second
/// thread while a step runs, it raises ``RuntimeError``.
#[pyclass(module = "ingetrazo_core")]
pub struct PhysicsWorld {
    inner: World,
}

fn spec(matrix: Option<Doubles<'_>>, density: f64, friction: f64, bounce: f64, kind: &str,
        ccd: bool) -> Result<Spec> {
    let matrix = matrix.as_ref().map(matrix4).transpose()?.unwrap_or(IDENTITY);
    Ok(Spec { matrix, density, friction, bounce, kind: Kind::parse(kind)?, ccd })
}

#[pymethods]
impl PhysicsWorld {
    #[new]
    #[pyo3(signature = (origin=None, gravity=None))]
    fn new(origin: Option<Doubles<'_>>, gravity: Option<Doubles<'_>>) -> PyResult<Self> {
        let o = origin.as_ref().map(|v| three(v, "origin")).transpose()?.unwrap_or([0.0; 3]);
        let g = gravity.as_ref().map(|v| three(v, "gravity")).transpose()?
            .unwrap_or([0.0, 0.0, -9.81]);
        Ok(Self { inner: World::new(o, g)? })
    }

    /// Live bodies, fixed meshes included.
    fn __len__(&self) -> usize {
        self.inner.len()
    }

    /// A fixed, two-sided mesh of ``triangles`` (T,3,3). Its matrix is the
    /// identity; ``set_pose`` moves it.
    #[pyo3(signature = (triangles, friction=0.6, bounce=0.0))]
    fn add_static(&mut self, py: Python<'_>, triangles: Doubles<'_>, friction: f64, bounce: f64)
        -> PyResult<i64> {
        if triangles.shape().len() != 3 || triangles.shape()[1..] != [3, 3] {
            return Err(PyValueError::new_err("triangles must be (T, 3, 3)"));
        }
        let t = doubles(&triangles);
        let w = &mut self.inner;
        Ok(py.detach(|| w.add_static(&t, friction, bounce))?)
    }

    /// A box of full sizes ``size``, centred on ``matrix``.
    #[pyo3(signature = (size, matrix=None, density=1000.0, friction=0.6, bounce=0.0,
                        kind="dynamic", ccd=false))]
    #[allow(clippy::too_many_arguments)]
    fn add_box(&mut self, size: Doubles<'_>, matrix: Option<Doubles<'_>>, density: f64,
               friction: f64, bounce: f64, kind: &str, ccd: bool) -> PyResult<i64> {
        let s = spec(matrix, density, friction, bounce, kind, ccd)?;
        Ok(self.inner.add_box(three(&size, "size")?, &s)?)
    }

    /// A ball centred on ``matrix``.
    #[pyo3(signature = (radius, matrix=None, density=1000.0, friction=0.6, bounce=0.0,
                        kind="dynamic", ccd=false))]
    #[allow(clippy::too_many_arguments)]
    fn add_ball(&mut self, radius: f64, matrix: Option<Doubles<'_>>, density: f64, friction: f64,
                bounce: f64, kind: &str, ccd: bool) -> PyResult<i64> {
        Ok(self.inner.add_ball(radius, &spec(matrix, density, friction, bounce, kind, ccd)?)?)
    }

    /// A capsule along Z of total height ``height``, centred on ``matrix``.
    #[pyo3(signature = (radius, height, matrix=None, density=1000.0, friction=0.6, bounce=0.0,
                        kind="dynamic", ccd=false))]
    #[allow(clippy::too_many_arguments)]
    fn add_capsule(&mut self, radius: f64, height: f64, matrix: Option<Doubles<'_>>, density: f64,
                   friction: f64, bounce: f64, kind: &str, ccd: bool) -> PyResult<i64> {
        let s = spec(matrix, density, friction, bounce, kind, ccd)?;
        Ok(self.inner.add_capsule(radius, height, &s)?)
    }

    /// A cylinder along Z, centred on ``matrix``.
    #[pyo3(signature = (radius, height, matrix=None, density=1000.0, friction=0.6, bounce=0.0,
                        kind="dynamic", ccd=false))]
    #[allow(clippy::too_many_arguments)]
    fn add_cylinder(&mut self, radius: f64, height: f64, matrix: Option<Doubles<'_>>,
                    density: f64, friction: f64, bounce: f64, kind: &str, ccd: bool)
        -> PyResult<i64> {
        let s = spec(matrix, density, friction, bounce, kind, ccd)?;
        Ok(self.inner.add_cylinder(radius, height, &s)?)
    }

    /// The convex hull of ``points`` (N,3), which are given from ``matrix``.
    #[pyo3(signature = (points, matrix=None, density=1000.0, friction=0.6, bounce=0.0,
                        kind="dynamic", ccd=false))]
    #[allow(clippy::too_many_arguments)]
    fn add_hull(&mut self, py: Python<'_>, points: Doubles<'_>, matrix: Option<Doubles<'_>>,
                density: f64, friction: f64, bounce: f64, kind: &str, ccd: bool)
        -> PyResult<i64> {
        if points.shape().len() != 2 || points.shape()[1] != 3 {
            return Err(PyValueError::new_err("points must be (N, 3)"));
        }
        let s = spec(matrix, density, friction, bounce, kind, ccd)?;
        let p = doubles(&points);
        let w = &mut self.inner;
        Ok(py.detach(|| w.add_hull(&p, &s))?)
    }

    /// One rigid body of 1 to 256 convex ``parts``: each (N,3) points given
    /// from ``matrix``, as in ``add_hull``. A part that is a box along the
    /// axes is the cheapest and steadiest. Mass adds up part by part: where
    /// two overlap it counts twice.
    #[pyo3(signature = (parts, matrix=None, density=1000.0, friction=0.6, bounce=0.0,
                        kind="dynamic", ccd=false))]
    #[allow(clippy::too_many_arguments)]
    fn add_compound(&mut self, py: Python<'_>, parts: &Bound<'_, PyAny>,
                    matrix: Option<Doubles<'_>>, density: f64, friction: f64, bounce: f64,
                    kind: &str, ccd: bool) -> PyResult<i64> {
        let s = spec(matrix, density, friction, bounce, kind, ccd)?;
        let mut all = Vec::new();
        for (i, part) in parts.try_iter()?.enumerate() {
            if i == MOST_PARTS {
                return Err(PyValueError::new_err(format!("parts must be at most {MOST_PARTS}")));
            }
            let p = part?.extract::<Doubles<'_>>().ok()
                .filter(|p| p.shape().len() == 2 && p.shape()[1] == 3)
                .ok_or_else(|| PyValueError::new_err(format!("parts[{i}] must be (N, 3)")))?;
            all.push(doubles(&p));
        }
        let w = &mut self.inner;
        Ok(py.detach(|| w.add_compound(&all, &s))?)
    }

    /// Takes a body out, with its joints.
    fn remove(&mut self, id: i64) -> PyResult<()> {
        Ok(self.inner.remove(id)?)
    }

    /// Puts a body somewhere else, its velocity kept. A kinematic one goes
    /// there during the next step instead, pushing what it meets.
    fn set_pose(&mut self, id: i64, matrix: Doubles<'_>) -> PyResult<()> {
        Ok(self.inner.set_pose(id, &matrix4(&matrix)?)?)
    }

    /// (6,): metres per second of the centre of mass, radians per second.
    fn velocity<'py>(&self, py: Python<'py>, id: i64) -> PyResult<Bound<'py, PyArray1<f64>>> {
        Ok(PyArray1::from_slice(py, &self.inner.velocity(id)?))
    }

    /// None keeps what it has of either. A kinematic body goes on at this
    /// speed until placed again; a fixed one ignores it.
    #[pyo3(signature = (id, linear=None, angular=None))]
    fn set_velocity(&mut self, id: i64, linear: Option<Doubles<'_>>,
                    angular: Option<Doubles<'_>>) -> PyResult<()> {
        let v = linear.as_ref().map(|v| three(v, "linear")).transpose()?;
        let w = angular.as_ref().map(|v| three(v, "angular")).transpose()?;
        Ok(self.inner.set_velocity(id, v, w)?)
    }

    /// An ``impulse`` (N·s) at a world point, or at the centre of mass.
    /// Only dynamic bodies feel it.
    #[pyo3(signature = (id, impulse, at=None))]
    fn push(&mut self, id: i64, impulse: Doubles<'_>, at: Option<Doubles<'_>>) -> PyResult<()> {
        let at = at.as_ref().map(|v| three(v, "at")).transpose()?;
        Ok(self.inner.push(id, three(&impulse, "impulse")?, at)?)
    }

    /// Throws every dynamic body within ``radius`` away from ``centre``:
    /// ``speed`` at the centre, falling to 0 at the radius. How many.
    fn blast(&mut self, centre: Doubles<'_>, radius: f64, speed: f64) -> PyResult<usize> {
        Ok(self.inner.blast(three(&centre, "centre")?, radius, speed)?)
    }

    /// Kilograms; infinite for a body that is not dynamic.
    fn mass(&self, id: i64) -> PyResult<f64> {
        Ok(self.inner.mass(id)?)
    }

    fn wake(&mut self, id: i64) -> PyResult<()> {
        Ok(self.inner.wake(id)?)
    }

    /// Which of ``ids`` are asleep AND have the pose they had before the
    /// last step: nothing to redraw. Fixed bodies sleep always.
    fn sleeping<'py>(&self, py: Python<'py>, ids: &Bound<'py, PyAny>)
        -> PyResult<Bound<'py, PyArray1<bool>>> {
        let v = ids_of(ids)?.into_iter().map(|i| self.inner.sleeping(i))
            .collect::<Result<Vec<bool>>>()?;
        Ok(PyArray1::from_vec(py, v))
    }

    /// ``a`` turns against ``b`` about ``axis`` through ``point`` (world);
    /// None is the world. Angles and speeds are positive as ``a`` turns
    /// right-handed about ``axis``: ``hinge(door, None, p, (0, 0, 1),
    /// motor=(1, 500))`` turns the door to positive yaw, ``hinge(None, door,
    /// ...)`` the other way. ``limits``: the least and the most, in radians
    /// from the pose of now. ``motor``: (rad/s, most torque in N·m).
    #[pyo3(signature = (a, b, point, axis, limits=None, motor=None))]
    fn hinge(&mut self, a: Option<i64>, b: Option<i64>, point: Doubles<'_>, axis: Doubles<'_>,
             limits: Option<(f64, f64)>, motor: Option<(f64, f64)>) -> PyResult<i64> {
        Ok(self.inner.hinge(a, b, three(&point, "point")?, three(&axis, "axis")?, limits, motor)?)
    }

    fn ball_joint(&mut self, a: Option<i64>, b: Option<i64>, point: Doubles<'_>) -> PyResult<i64> {
        Ok(self.inner.ball_joint(a, b, three(&point, "point")?)?)
    }

    /// Keeps two bodies as they are now, one to the other.
    fn weld(&mut self, a: Option<i64>, b: Option<i64>) -> PyResult<i64> {
        Ok(self.inner.weld(a, b)?)
    }

    /// A hinge's motor: ``speed`` in rad/s, with ``hinge``'s sign, and the
    /// most ``torque`` in N·m it may use (0 lets it swing free).
    fn set_motor(&mut self, joint: i64, speed: f64, torque: f64) -> PyResult<()> {
        Ok(self.inner.set_motor(joint, speed, torque)?)
    }

    /// Nothing if a body of it was removed before.
    fn remove_joint(&mut self, id: i64) -> PyResult<()> {
        Ok(self.inner.remove_joint(id)?)
    }

    /// The first body hit within ``reach``: ``(distance, id, normal)``, the
    /// normal towards the ray; distance 0 from inside a solid. Ids of
    /// ``skip`` that no longer exist do no harm.
    #[pyo3(signature = (origin, direction, reach, skip=None))]
    #[allow(clippy::type_complexity)]
    fn ray(&mut self, origin: Doubles<'_>, direction: Doubles<'_>, reach: f64,
           skip: Option<&Bound<'_, PyAny>>) -> PyResult<Option<(f64, i64, (f64, f64, f64))>> {
        let skip = skip.map(ids_of).transpose()?.unwrap_or_default().into_iter().collect();
        let hit = self.inner.ray(three(&origin, "origin")?, three(&direction, "direction")?,
                                 reach, &skip)?;
        Ok(hit.map(|h| (h.distance, h.id, (h.normal.x, h.normal.y, h.normal.z))))
    }

    /// Lets ``dt`` seconds go by, in one to four equal steps of about 1/60
    /// and 1/48 at most (time beyond them is dropped). How many: 0 when
    /// ``dt`` is under 1/240 s, which waits for the next call.
    fn step(&mut self, py: Python<'_>, dt: f64) -> PyResult<usize> {
        let w = &mut self.inner;
        Ok(py.detach(|| w.step(dt))?)
    }

    /// (N,4,4) matrices of ``ids``.
    fn poses<'py>(&self, py: Python<'py>, ids: &Bound<'py, PyAny>)
        -> PyResult<Bound<'py, PyArray3<f64>>> {
        let ids = ids_of(ids)?;
        let mut out = Vec::with_capacity(16 * ids.len());
        for &i in &ids {
            out.extend(self.inner.pose(i)?.into_iter().flatten());
        }
        PyArray1::from_vec(py, out).reshape([ids.len(), 4, 4])
    }

    /// The contacts that began during the last ``step``: ids (K,2), lower
    /// first, and the strongest impulse (N·s) between the two in it.
    #[allow(clippy::type_complexity)]
    fn contacts<'py>(&self, py: Python<'py>)
        -> PyResult<(Bound<'py, numpy::PyArray2<i64>>, Bound<'py, PyArray1<f64>>)> {
        let c = self.inner.contacts();
        let ids: Vec<i64> = c.iter().flat_map(|c| [c.0, c.1]).collect();
        let ids = PyArray1::from_vec(py, ids).reshape([c.len(), 2])?;
        Ok((ids, PyArray1::from_vec(py, c.iter().map(|c| c.2).collect())))
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<PhysicsWorld>()
}

#[cfg(test)]
mod tests {
    use super::*;

    const O: DVec3 = DVec3::new(500_000.0, 8_000_000.0, 3_800.0);

    fn at(x: f64, y: f64, z: f64) -> Spec {
        let mut s = Spec::default();
        (s.matrix[0][3], s.matrix[1][3], s.matrix[2][3]) = (x, y, z);
        s
    }

    fn world() -> World {
        World::new([0.0; 3], [0.0, 0.0, -9.81]).unwrap()
    }

    /// A rectangle `a`, `a+u`, `a+u+v`, `a+v` of `n` x `n` cells; `messy`
    /// flips the winding of one triangle in three.
    fn sheet(a: DVec3, u: DVec3, v: DVec3, n: usize, messy: bool) -> Vec<f64> {
        let p = |i: usize, j: usize| a + u * (i as f64 / n as f64) + v * (j as f64 / n as f64);
        let mut out = Vec::new();
        for i in 0..n {
            for j in 0..n {
                let q = [p(i, j), p(i + 1, j), p(i + 1, j + 1), p(i, j + 1)];
                for (k, t) in [[q[0], q[1], q[2]], [q[0], q[2], q[3]]].into_iter().enumerate() {
                    let flip = messy && (i * 7 + j * 5 + k) % 3 == 0;
                    let t = if flip { [t[0], t[2], t[1]] } else { t };
                    out.extend(t.iter().flat_map(|c| c.to_array()));
                }
            }
        }
        out
    }

    fn floor(half: f64, n: usize, messy: bool) -> Vec<f64> {
        sheet(DVec3::new(-half, -half, 0.0), DVec3::X * 2.0 * half, DVec3::Y * 2.0 * half, n, messy)
    }

    fn place(w: &World, id: i64) -> DVec3 {
        let m = w.pose(id).unwrap();
        DVec3::new(m[0][3], m[1][3], m[2][3])
    }

    fn run(w: &mut World, steps: usize) {
        for _ in 0..steps {
            assert_eq!(w.step(STEP).unwrap(), 1);
        }
    }

    /// Frame times: even, the 16 and 17 ms of a timer, anything between 10
    /// and 25 ms, and a slow machine's.
    fn frames(kind: usize, i: usize) -> f64 {
        let noise = (i as u64).wrapping_mul(0x9E37_79B9_7F4A_7C15).rotate_left(29)
            .wrapping_mul(0xBF58_476D_1CE4_E5B9) >> 40;
        match kind {
            0 => STEP,
            1 => [0.016, 0.017][i % 2],
            2 => 0.010 + 0.015 * noise as f64 / (1u64 << 24) as f64,
            _ => 0.05,
        }
    }

    /// Turns a matrix by `a` about Z, where it stands.
    fn turned(mut s: Spec, a: f64) -> Spec {
        (s.matrix[0][0], s.matrix[0][1]) = (a.cos(), -a.sin());
        (s.matrix[1][0], s.matrix[1][1]) = (a.sin(), a.cos());
        s
    }

    fn shape(w: &mut World, kind: usize, l: f64, s: &Spec) -> i64 {
        match kind {
            0 => w.add_box([l; 3], s),
            1 => w.add_ball(l / 2.0, s),
            2 => w.add_cylinder(l / 3.0, l, s),
            3 => w.add_box([l * 1.2, l * 0.6, l * 0.1], s),
            4 => w.add_capsule(l * 0.15, l, s),
            _ => {
                let p: Vec<f64> = (0..60).map(|i| l * 0.5 * ((i * i * 7 + 3 * i) as f64).sin())
                    .collect();
                w.add_hull(&p, s)
            }
        }.unwrap()
    }

    #[test]
    fn no_shape_crosses_a_sheet() {
        for (kind, n, messy) in
            (0..4).flat_map(|k| [(k, 1, false), (k, 20, false), (k, 1, true), (k, 20, true)]) {
            for what in 0..6 {
                for speed in [2.0, 5.0, 15.0, 40.0, 100.0, 300.0] {
                    for k in 0..24 {
                        let mut w = World::new([0.0; 3], [0.0; 3]).unwrap();
                        w.add_static(&sheet(DVec3::new(0.0, -5.0, -5.0), DVec3::Y * 10.0,
                                            DVec3::Z * 10.0, n, messy), 0.6, 0.0).unwrap();
                        let f = k as f64 / 24.0;
                        let side = [1.0, -1.0][k % 2];
                        let mut s = turned(at(side * (1.0 + f), f * 2.0, -f * 1.7), f * 3.0);
                        s.ccd = k % 3 == 0;
                        let id = shape(&mut w, what, [0.05, 0.3][k / 2 % 2], &s);
                        w.set_velocity(id, Some([-side * speed, speed * 0.1 * f, 0.0]),
                                       Some([f * 20.0, 5.0, 0.0])).unwrap();
                        for i in 0..90 {
                            w.step(frames(kind, i)).unwrap();
                            let m = w.centre(id);
                            assert!(side * m.x > 0.0, "shape {what} at {speed} m/s, frames {kind}, \
                                                       mesh {n} {messy}, \
                                                       try {k}: {m}");
                        }
                    }
                }
            }
        }
    }

    impl World {
        /// The centre of mass, in world coordinates.
        fn centre(&self, id: i64) -> DVec3 {
            self.sim.bodies[self.slots[&id].body].center_of_mass().as_dvec3() + self.origin
        }

        fn asleep(&self, ids: &[i64]) -> bool {
            ids.iter().all(|i| self.sleeping(*i).unwrap())
        }
    }

    /// A closed room of single sheets, 4 m each way.
    fn room(n: usize, messy: bool) -> Vec<f64> {
        let (x, y, z) = (DVec3::X * 4.0, DVec3::Y * 4.0, DVec3::Z * 4.0);
        let o = DVec3::new(-2.0, -2.0, 0.0);
        [sheet(o, x, y, n, messy), sheet(o + z, x, y, n, messy), sheet(o, x, z, n, messy),
         sheet(o + y, x, z, n, messy), sheet(o, y, z, n, messy), sheet(o + x, y, z, n, messy)]
            .concat()
    }

    #[test]
    fn a_heap_stays_in_its_room_and_sleeps() {
        for (kind, n, messy, l, many) in [(0, 1, false, 0.2, 300), (1, 8, true, 0.1, 300),
                                          (2, 40, true, 0.05, 300), (2, 1, true, 0.2, 300),
                                          (3, 8, false, 0.2, 300), (2, 8, true, 0.5, 60)] {
            let mut w = world();
            w.add_static(&room(n, messy), 0.6, 0.0).unwrap();
            let per = ((3.2 / (l * 1.2)) as usize).min(9);
            let ids: Vec<i64> = (0..many).map(|k| {
                let (i, j, up) = (k % per, k / per % per, k / per / per);
                let half = per as f64 / 2.0;
                let g = l * 1.2;
                let s = at((i as f64 - half) * g + 0.01 * (up % 3) as f64, (j as f64 - half) * g,
                           0.4 + up as f64 * g);
                shape(&mut w, k % 6, l, &turned(s, k as f64 * 0.37))
            }).collect();
            for i in 0..5000 {
                w.step(frames(kind, i)).unwrap();
                if i == 300 {
                    assert!(w.blast([0.0, 0.0, 0.1], 3.0, 25.0).unwrap() > many / 2);
                }
                for id in &ids {
                    let p = w.centre(*id);
                    assert!(p.x.abs() < 2.0 && p.y.abs() < 2.0 && p.z > 0.0 && p.z < 4.0,
                            "frames {kind}, mesh {n} {messy}, size {l}: {p}");
                }
                if i > 400 && w.asleep(&ids) {
                    break;
                }
            }
            // A few may go on rolling about, more of the smallest.
            let awake = ids.iter().filter(|i| !w.sleeping(**i).unwrap()).count();
            let most = if l < 0.1 { many / 5 } else { many / 50 };
            assert!(awake <= most, "frames {kind} size {l}: {awake}");
        }
    }

    /// Ten courses of ten blocks, half blocks at every other course's ends.
    fn wall(w: &mut World, size: [f64; 3], base: DVec3) -> Vec<i64> {
        let [l, d, h] = size;
        let mut ids = Vec::new();
        for r in 0..10 {
            for c in 0..10 + r % 2 {
                let (mut x, mut long) = ((c as f64 - (r % 2) as f64 / 2.0) * l, l);
                if r % 2 == 1 && (c == 0 || c == 10) {
                    x += if c == 0 { l / 4.0 } else { -l / 4.0 };
                    long = l / 2.0;
                }
                let p = base + DVec3::new(x, 0.0, (r as f64 + 0.5) * h);
                ids.push(w.add_box([long, d, h], &at(p.x, p.y, p.z)).unwrap());
            }
        }
        ids
    }

    #[test]
    fn a_wall_stands_and_sleeps() {
        for kind in 0..4 {
            for size in [[0.39, 0.14, 0.19], [0.05, 0.025, 0.025], [1.0, 0.3, 0.5]] {
                let mut w = world();
                w.add_static(&floor(20.0, 10, true), 0.6, 0.0).unwrap();
                let ids = wall(&mut w, size, DVec3::ZERO);
                let start: Vec<DVec3> = ids.iter().map(|i| place(&w, *i)).collect();
                let steps = (0..600).find(|i| {
                    w.step(frames(kind, *i)).unwrap();
                    w.asleep(&ids)
                });
                let moved = ids.iter().zip(&start).map(|(i, p)| place(&w, *i).distance(*p))
                    .fold(0.0, f64::max);
                assert!(steps.is_some() && moved < 0.004, "{kind} {size:?}: {steps:?} {moved}");
                // Eight from the bottom (over four, friction may hold an
                // arch): all above wakes, and something falls.
                (1..9).for_each(|i| w.remove(ids[i]).unwrap());
                w.step(STEP).unwrap();
                w.step(STEP).unwrap();
                let above = &ids[10..];
                assert!(above.iter().all(|i| !w.sleeping(*i).unwrap()));
                run(&mut w, 300);
                assert!(above.iter().zip(&start[10..])
                    .any(|(i, p)| p.z - place(&w, *i).z > size[2] / 2.0));
            }
        }
    }

    #[test]
    fn a_rolling_cylinder_stops_and_a_dropped_one_stands() {
        for solid in [true, false] {
            let mut w = world();
            if solid {
                w.add_box([40.0, 40.0, 1.0],
                          &Spec { kind: Kind::Fixed, ..at(0.0, 0.0, -0.5) }).unwrap();
            } else {
                w.add_static(&floor(20.0, 10, true), 0.6, 0.0).unwrap();
            }
            let mut s = at(0.0, 0.0, 0.3);
            (s.matrix[0], s.matrix[2]) = ([0.0, 0.0, 1.0, 0.0], [-1.0, 0.0, 0.0, 0.3]);
            let log = w.add_cylinder(0.3, 1.0, &s).unwrap();
            assert!((w.mass(log).unwrap() / (std::f64::consts::PI * 90.0) - 1.0).abs() < 1e-3);
            let drum = w.add_cylinder(0.5, 0.8, &at(5.0, 0.0, 2.0)).unwrap();
            w.set_velocity(log, Some([0.0, 1.0, 0.0]), None).unwrap();
            run(&mut w, 600);
            assert!(w.asleep(&[log, drum]) && (0.5..4.0).contains(&place(&w, log).y));
            assert!(place(&w, drum).distance(DVec3::new(5.0, 0.0, 0.4)) < 0.05,
                    "{}", place(&w, drum));
        }
    }

    fn corners(size: [f64; 3], at: [f64; 3]) -> Vec<f64> {
        (0..8).flat_map(|i| {
            [0, 1, 2].map(|k| at[k] + size[k] * ((i >> k & 1) as f64 - 0.5))
        }).collect()
    }

    /// The floors everything must be at home on: one block, and triangles.
    fn ground(w: &mut World, solid: bool) -> i64 {
        if solid {
            w.add_box([40.0, 40.0, 1.0], &Spec { kind: Kind::Fixed, ..at(0.0, 0.0, -0.5) })
        } else {
            w.add_static(&floor(20.0, 10, true), 0.6, 0.0)
        }.unwrap()
    }

    #[test]
    fn hulls_are_as_steady_as_boxes() {
        for solid in [true, false] {
            let mut w = world();
            ground(&mut w, solid);
            let mut ids = Vec::new();
            let mut add = |w: &mut World, size: [f64; 3], p: [f64; 3]| {
                let id = w.add_hull(&corners(size, [0.0; 3]), &at(p[0], p[1], p[2])).unwrap();
                ids.push((id, DVec3::from_array(p)));
            };
            add(&mut w, [0.4, 0.3, 0.2], [0.0, 5.0, 0.1]);
            add(&mut w, [0.4, 0.3, 0.2], [0.0, 5.0, 0.3]);
            for r in 0..6 {
                for c in 0..8 + r % 2 {
                    let (mut x, mut l) = ((c as f64 - (r % 2) as f64 / 2.0) * 0.4, 0.39);
                    if r % 2 == 1 && (c == 0 || c == 8) {
                        (x, l) = (x + if c == 0 { 0.1 } else { -0.1 }, 0.19);
                    }
                    add(&mut w, [l, 0.19, 0.14], [x, 0.0, (r as f64 + 0.5) * 0.14]);
                }
            }
            let all: Vec<i64> = ids.iter().map(|i| i.0).collect();
            let slept = (0..200).any(|_| {
                w.step(STEP).unwrap();
                w.asleep(&all)
            });
            let moved = ids.iter().map(|(i, p)| place(&w, *i).distance(*p)).fold(0.0, f64::max);
            let twist = all.iter().map(|i| w.pose(*i).unwrap()[1][0].abs()).fold(0.0, f64::max);
            assert!(slept && moved < 0.002 && twist < 1e-3, "{solid} {slept} {moved} {twist}");
        }
    }

    #[test]
    fn what_lands_flat_stays_where_it_lands() {
        for solid in [true, false] {
            for k in 0..120 {
                let mut w = world();
                ground(&mut w, solid);
                let z = 0.05 + k as f64 * 0.05;
                let ids = [w.add_cylinder(0.1, 0.2, &at(0.0, 0.0, z + 0.1)).unwrap(),
                           w.add_cylinder(0.5, 0.8, &at(4.0, 0.0, z + 0.4)).unwrap(),
                           w.add_box([0.5, 0.4, 0.3], &at(8.0, 0.0, z + 0.15)).unwrap(),
                           w.add_hull(&corners([0.5, 0.4, 0.3], [0.0; 3]),
                                      &at(12.0, 0.0, z + 0.15)).unwrap()];
                run(&mut w, 240);
                for (i, id) in ids.into_iter().enumerate() {
                    let p = place(&w, id);
                    let far = (p.x - 4.0 * i as f64).hypot(p.y);
                    assert!(far < 0.02 && w.pose(id).unwrap()[2][2] > 0.999,
                            "{solid}, {i} from {z}: {far} {:?}", w.pose(id).unwrap());
                }
            }
        }
    }

    /// A top on four legs, its origin on the floor: 0.8 x 0.6 x 0.75 m.
    fn table() -> Vec<Vec<f64>> {
        let mut parts = vec![corners([0.8, 0.6, 0.05], [0.0, 0.0, 0.725])];
        for (x, y) in [(-0.37, -0.27), (0.37, -0.27), (-0.37, 0.27), (0.37, 0.27)] {
            parts.push(corners([0.06, 0.06, 0.7], [x, y, 0.35]));
        }
        parts
    }

    #[test]
    fn a_table_is_one_body() {
        for solid in [true, false] {
            let mut w = world();
            let floor = ground(&mut w, solid);
            let t = w.add_compound(&table(), &at(1.0, 2.0, 0.5)).unwrap();
            let kg = 1000.0 * (0.8 * 0.6 * 0.05 + 4.0 * 0.06 * 0.06 * 0.7);
            assert!((w.mass(t).unwrap() / kg - 1.0).abs() < 1e-4 && w.len() == 2);
            // Between the legs there is nothing; the top is there at once.
            let free = HashSet::new();
            let under = w.ray([1.0, 0.0, 0.8], [0.0, 1.0, 0.0], 9.0, &free).unwrap();
            let top = w.ray([1.0, 2.0, 9.0], [0.0, 0.0, -1.0], 99.0, &free).unwrap().unwrap();
            assert!(under.is_none() && top.id == t && (top.distance - 7.75).abs() < 1e-4);
            // It lands on four feet: one contact, as one body's.
            let mut told = Vec::new();
            for _ in 0..200 {
                w.step(STEP).unwrap();
                told.extend(w.contacts().to_vec());
            }
            let p = place(&w, t);
            assert!(p.distance(DVec3::new(1.0, 2.0, 0.0)) < 0.01 && w.asleep(&[t]), "{p}");
            assert_eq!(told.len(), 1, "{told:?}");
            assert_eq!((told[0].0, told[0].1), (floor, t));
            let hit = kg * (2.0f64 * 9.81 * 0.5).sqrt();
            assert!((told[0].2 / hit - 1.0).abs() < 0.15, "{} {hit}", told[0].2);
            // Something put on it stays there; under it, it goes through.
            let b = w.add_box([0.2; 3], &at(1.0, 2.0, 0.9)).unwrap();
            let u = w.add_ball(0.1, &at(1.0, 2.0, 0.2)).unwrap();
            run(&mut w, 200);
            assert!((place(&w, b).z - 0.85).abs() < 0.005 && (place(&w, u).z - 0.1).abs() < 0.005);
            // Blasts, joints, removal.
            assert_eq!(w.blast([1.0, 2.0, 0.0], 5.0, 3.0).unwrap(), 3);
            w.weld(Some(t), Some(b)).unwrap();
            run(&mut w, 100);
            w.remove(t).unwrap();
            run(&mut w, 100);
            assert!(w.pose(t).is_err() && w.parts.is_empty() && w.len() == 3);
        }
    }

    #[test]
    fn compounds_do_not_cross_sheets() {
        // An L of a box and a wedge, and a table, thrown at one sheet.
        let wedge: Vec<f64> = [[0.2, 0.0, 0.0], [0.6, 0.0, 0.0], [0.2, 0.2, 0.0], [0.6, 0.2, 0.0],
                               [0.2, 0.0, 0.2], [0.2, 0.2, 0.2]].concat();
        let ell = vec![corners([0.2, 0.2, 0.8], [0.1, 0.1, 0.4]), wedge];
        for (kind, n) in (0..4).flat_map(|k| [(k, 1), (k, 20)]) {
            for (what, parts) in [&ell, &table()].into_iter().enumerate() {
                for speed in [2.0, 15.0, 60.0, 300.0] {
                    for k in 0..12 {
                        let mut w = World::new([0.0; 3], [0.0; 3]).unwrap();
                        w.add_static(&sheet(DVec3::new(0.0, -5.0, -5.0), DVec3::Y * 10.0,
                                            DVec3::Z * 10.0, n, true), 0.6, 0.0).unwrap();
                        let s = turned(at(2.0, 0.0, 0.0), k as f64 * 0.7);
                        let id = w.add_compound(parts, &s).unwrap();
                        w.set_velocity(id, Some([-speed, 0.0, 0.0]),
                                       Some([k as f64, 5.0, 0.0])).unwrap();
                        for i in 0..90 {
                            w.step(frames(kind, i)).unwrap();
                            let c = w.centre(id);
                            if c.y.abs().max(c.z.abs()) > 4.5 {
                                break; // off the sheet's edge
                            }
                            assert!(c.x > 0.0, "{what} at {speed}, {kind} {n}, try {k}: {c}");
                        }
                    }
                }
            }
        }
    }

    #[test]
    fn a_wrong_part_is_named() {
        let mut w = world();
        let good = corners([1.0; 3], [0.0; 3]);
        let mut say = |p: &[Vec<f64>]| match w.add_compound(p, &Spec::default()) {
            Err(Error::Value(m)) => m,
            other => panic!("{other:?}"),
        };
        assert!(say(&[]).contains("1 to 256") && say(&vec![good.clone(); 257]).contains("256"));
        assert!(say(&[good.clone(), vec![0.0; 24]]).starts_with("parts[1]:"));
        assert!(say(&[good.clone(), good.clone(), vec![f64::NAN; 12]]).starts_with("parts[2]:"));
        assert!(w.add_compound(&vec![good; 256], &Spec::default()).is_ok());
    }

    #[test]
    fn far_from_zero_is_the_same() {
        let go = |o: DVec3| {
            let mut w = World::new(o.to_array(), [0.0, 0.0, -9.81]).unwrap();
            let mut t = hills(60);
            for c in t.as_chunks_mut::<3>().0 {
                *c = (DVec3::from_array(*c) + o).to_array();
            }
            w.add_static(&t, 0.6, 0.0).unwrap();
            let ids: Vec<i64> = (0..60).map(|k| {
                let p = o + DVec3::new((k % 5) as f64 * 0.5, (k / 5 % 4) as f64 * 0.5,
                                       2.0 + (k / 20) as f64 * 0.5);
                shape(&mut w, k % 6, 0.25, &at(p.x, p.y, p.z))
            }).collect();
            run(&mut w, 30);
            let hit = w.ray((o + DVec3::Z * 20.0).to_array(), [0.0, 0.0, -1.0], 50.0,
                            &HashSet::new()).unwrap().unwrap();
            (ids.iter().map(|i| place(&w, *i) - o).collect::<Vec<_>>(), hit.distance)
        };
        let (a, da) = go(DVec3::ZERO);
        let (b, db) = go(O);
        let gap = a.iter().zip(&b).map(|(p, q)| p.distance(*q)).fold(0.0, f64::max);
        assert!(gap < 1e-3 && (da - db).abs() < 1e-4, "{gap}");
    }

    #[test]
    fn points_given_from_afar_keep_their_place() {
        // A hull in world coordinates with the identity as its matrix.
        let mut w = World::new(O.to_array(), [0.0, 0.0, 0.0]).unwrap();
        let p: Vec<f64> = (0..8).flat_map(|i| {
            (O + DVec3::new((i & 1) as f64, (i >> 1 & 1) as f64, (i >> 2) as f64)).to_array()
        }).collect();
        let id = w.add_hull(&p, &Spec::default()).unwrap();
        let spot = |w: &World| {
            let m = w.pose(id).unwrap();
            DVec3::from_array(std::array::from_fn(|i| {
                m[i][0] * p[21] + m[i][1] * p[22] + m[i][2] * p[23] + m[i][3]
            }))
        };
        assert!(spot(&w).distance(O + DVec3::ONE) < 1e-6);
        w.set_velocity(id, Some([0.0; 3]), Some([0.0, 0.0, std::f64::consts::FRAC_PI_2])).unwrap();
        run(&mut w, 60);
        assert!(spot(&w).distance(O + DVec3::new(0.0, 1.0, 1.0)) < 2e-2, "{}", spot(&w) - O);
    }

    /// The yaw of a body.
    fn yaw(w: &World, id: i64) -> f64 {
        let m = w.pose(id).unwrap();
        m[1][0].atan2(m[0][0])
    }

    #[test]
    fn hinges_turn_the_way_of_the_first_body() {
        for kind in 0..4 {
            for first in [true, false] {
                let mut w = world();
                let door = w.add_box([0.9, 0.04, 2.0], &at(0.45, 0.0, 1.0)).unwrap();
                let (a, b) = if first { (Some(door), None) } else { (None, Some(door)) };
                let j = w.hinge(a, b, [0.0, 0.0, 1.0], [0.0, 0.0, 1.0], Some((-0.5, 1.0)),
                                Some((1.0, 500.0))).unwrap();
                let sign = if first { 1.0 } else { -1.0 };
                let mut t = 0.0;
                for i in 0..20 {
                    t += frames(kind, i);
                    w.step(frames(kind, i)).unwrap();
                }
                assert!((yaw(&w, door) - sign * t.min(1.0)).abs() < 0.06, "{}", yaw(&w, door));
                (0..200).for_each(|i| { w.step(frames(kind, i)).unwrap(); });
                assert!((yaw(&w, door) - sign).abs() < 0.03, "{}", yaw(&w, door));
                w.set_motor(j, -2.0, 500.0).unwrap();
                (0..200).for_each(|i| { w.step(frames(kind, i)).unwrap(); });
                assert!((yaw(&w, door) + sign * 0.5).abs() < 0.03, "{}", yaw(&w, door));
                // Still hanging from its edge.
                let m = w.pose(door).unwrap();
                let edge = DVec3::new(m[0][3] - 0.45 * m[0][0], m[1][3] - 0.45 * m[1][0], m[2][3]);
                assert!(edge.distance(DVec3::Z) < 2e-3, "{edge}");
                w.remove_joint(j).unwrap();
                w.remove_joint(j).unwrap();
            }
        }
    }

    #[test]
    fn a_slow_motor_never_falls_asleep_and_a_weak_one_yields() {
        let mut w = world();
        let hand = w.add_box([1.0, 0.1, 0.1], &at(0.0, 0.0, 0.0)).unwrap();
        w.hinge(Some(hand), None, [0.0; 3], [0.0, 0.0, 1.0], None, Some((0.02, 100.0))).unwrap();
        run(&mut w, 1200);
        assert!((yaw(&w, hand) - 0.4).abs() < 0.01, "{}", yaw(&w, hand));
        // Lifting 10 kg held 1 m out takes 98 N·m.
        for (torque, lifts) in [(60.0, false), (200.0, true)] {
            let mut w = world();
            let arm = w.add_box([2.0, 0.1, 0.05], &at(1.0, 0.0, 0.0)).unwrap();
            assert!((w.mass(arm).unwrap() - 10.0).abs() < 1e-3);
            w.hinge(Some(arm), None, [0.0; 3], [0.0, -1.0, 0.0], None,
                    Some((0.5, torque))).unwrap();
            run(&mut w, 60);
            assert_eq!(place(&w, arm).z > 0.2, lifts, "{torque} {}", place(&w, arm));
        }
    }

    #[test]
    fn joints_hold() {
        for kind in 0..4 {
            let mut w = world();
            // A chain of ten links from the world, kicked; and two welded
            // boxes falling as one.
            let l = 0.2;
            let links: Vec<i64> = (0..10)
                .map(|i| w.add_capsule(0.03, l, &at(0.0, 0.0, -(i as f64 + 0.5) * l)).unwrap())
                .collect();
            w.ball_joint(None, Some(links[0]), [0.0; 3]).unwrap();
            for (i, p) in links.windows(2).enumerate() {
                w.ball_joint(Some(p[0]), Some(p[1]), [0.0, 0.0, -(i as f64 + 1.0) * l]).unwrap();
            }
            w.push(links[9], [2.0, 1.0, 0.0], None).unwrap();
            w.add_static(&sheet(DVec3::new(5.0, -5.0, -3.0), DVec3::X * 10.0, DVec3::Y * 10.0, 3,
                                true), 0.6, 0.0).unwrap();
            let (a, b) = (w.add_box([0.5; 3], &at(10.0, 0.0, 0.0)).unwrap(),
                          w.add_box([0.3; 3], &at(10.4, 0.0, 0.1)).unwrap());
            let weld = w.weld(Some(a), Some(b)).unwrap();
            let mut gap: f64 = 0.0;
            let end = |w: &World, id: i64, z: f64| {
                let m = w.pose(id).unwrap();
                DVec3::from_array(std::array::from_fn(|i| m[i][3] + m[i][2] * z))
            };
            let apart = |w: &World| {
                let (p, q) = (w.pose(a).unwrap(), place(w, b) - place(w, a));
                let local = DVec3::from_array(std::array::from_fn(|j| {
                    (0..3).map(|i| p[i][j] * q[i]).sum()
                }));
                local.distance(DVec3::new(0.4, 0.0, 0.1))
            };
            let (mut split, mut late): (f64, f64) = (0.0, 0.0);
            for i in 0..400 {
                w.step(frames(kind, i)).unwrap();
                gap = gap.max(end(&w, links[0], l / 2.0).length());
                for p in links.windows(2) {
                    gap = gap.max(end(&w, p[0], -l / 2.0).distance(end(&w, p[1], l / 2.0)));
                }
                // A hard landing stops one of the two a step before the
                // other: apart for that step, never for two.
                let now = apart(&w);
                (late, split) = (late.max(now.min(split)), now);
            }
            assert!(gap < 0.02 && late < 0.005, "{gap} {late}");
            // Taken apart, they collide again and go their ways.
            w.remove_joint(weld).unwrap();
            w.push(b, [0.0, 0.0, 200.0], None).unwrap();
            (0..60).for_each(|_| { w.step(STEP).unwrap(); });
            assert!(apart(&w) > 0.05);
            // Removing a link takes its joints with it.
            let joints = w.joints.len();
            w.remove(links[5]).unwrap();
            assert_eq!(w.joints.len(), joints - 2);
        }
    }

    #[test]
    fn contacts_tell_the_whole_blow() {
        for kind in 0..4 {
            for (bounce, v) in [(0.0, 5.0), (0.5, 5.0), (0.0, 0.5), (0.0, 40.0)] {
                let mut w = World::new([0.0; 3], [0.0; 3]).unwrap();
                let floor = w.add_static(&floor(5.0, 4, false), 0.6, 0.0).unwrap();
                let mut s = at(0.1, 0.2, 0.45);
                s.bounce = bounce;
                let ball = w.add_ball(0.15, &s).unwrap();
                w.set_velocity(ball, Some([0.0, 0.0, -v]), None).unwrap();
                let mut all = Vec::new();
                for i in 0..60 {
                    w.step(frames(kind, i)).unwrap();
                    all.extend_from_slice(w.contacts());
                }
                let blow = w.mass(ball).unwrap() * v * (1.0 + bounce);
                assert!(all.len() == 1 && (all[0].0, all[0].1) == (floor, ball)
                        && (all[0].2 / blow - 1.0).abs() < 0.05, "{kind} {v}: {all:?} {blow}");
            }
        }
    }

    #[test]
    fn time() {
        let mut w = world();
        let id = w.add_ball(0.1, &at(0.0, 0.0, 0.0)).unwrap();
        w.sim.gravity = rp::Vector::ZERO;
        w.set_velocity(id, Some([1.0, 0.0, 0.0]), None).unwrap();
        for (dt, n) in [(0.0, 0), (-1.0, 0), (0.003, 0), (0.003, 1), (0.010, 1), (STEP, 1),
                        (0.0208, 1), (0.022, 2), (0.034, 2), (0.05, 3), (1.0, 4), (1e300, 4)] {
            assert_eq!(w.step(dt).unwrap(), n, "{dt}");
        }
        // Every bit of it, but for what a second and an age left out.
        let t = 0.006 + 0.010 + STEP + 0.0208 + 0.022 + 0.034 + 0.05 + 2.0 * 4.0 / 48.0;
        assert!((place(&w, id).x - t).abs() < 1e-5, "{} {t}", place(&w, id).x);
        for dt in [f64::NAN, f64::INFINITY] {
            assert!(matches!(w.step(dt), Err(Error::Value(_))));
        }
    }

    #[test]
    fn kinematic_bodies_push_and_carry() {
        for kind in 0..4 {
            let mut w = world();
            w.add_static(&floor(20.0, 4, true), 0.6, 0.0).unwrap();
            let spec = |x: f64, z: f64| Spec { kind: Kind::Kinematic, ..at(x, 0.0, z) };
            let ram = w.add_box([0.2, 2.0, 1.0], &spec(-1.0, 0.5)).unwrap();
            let lift = w.add_box([2.0, 2.0, 0.2], &spec(10.0, 0.1)).unwrap();
            let (a, b) = (w.add_box([0.5; 3], &at(0.0, 0.0, 0.25)).unwrap(),
                          w.add_box([0.5; 3], &at(10.0, 0.0, 0.45)).unwrap());
            let mut t = 0.0;
            while t < 2.0 {
                t += frames(kind, 0);
                w.set_pose(ram, &at(-1.0 + t, 0.0, 0.5).matrix).unwrap();
                w.set_pose(lift, &at(10.0, 0.0, 0.1 + t).matrix).unwrap();
                w.step(frames(kind, 0)).unwrap();
            }
            assert!((place(&w, ram).x - t + 1.0).abs() < 1e-5);
            // Frozen otherwise: 1 m/s is kept where it stands.
            assert!(place(&w, a).x > t - 1.0 + 0.34, "{}", place(&w, a));
            assert!((place(&w, b).z - 0.45 - t).abs() < 0.03, "{}", place(&w, b));
            run(&mut w, 120);
            assert!((place(&w, ram).x - t + 1.0).abs() < 1e-5 && w.sleeping(ram).unwrap());
            // By speed, too, however slow.
            w.set_velocity(ram, Some([-0.02, 0.0, 0.0]), None).unwrap();
            run(&mut w, 300);
            assert!((place(&w, ram).x - t + 1.1).abs() < 1e-3, "{}", place(&w, ram));
        }
    }

    #[test]
    fn rays_see_what_was_just_put_there() {
        let mut w = world();
        let none = HashSet::new();
        let down = |w: &mut World, skip: &HashSet<i64>| {
            w.ray([0.0, 0.0, 10.0], [0.0, 0.0, -3.0], 50.0, skip).unwrap().map(|h| {
                assert!(h.normal.distance(DVec3::Z) < 1e-5);
                (h.id, (h.distance * 1e3).round() / 1e3)
            })
        };
        assert_eq!(down(&mut w, &none), None);
        let ground = w.add_static(&floor(5.0, 2, true), 0.6, 0.0).unwrap();
        assert_eq!(down(&mut w, &none), Some((ground, 10.0)));
        let b = w.add_box([1.0; 3], &at(0.1, 0.0, 2.5)).unwrap();
        assert_eq!(down(&mut w, &none), Some((b, 7.0)));
        assert_eq!(down(&mut w, &[b, 99].into()), Some((ground, 10.0)));
        w.set_pose(b, &at(0.1, 0.0, 4.5).matrix).unwrap();
        assert_eq!(down(&mut w, &none), Some((b, 5.0)));
        assert_eq!(w.ray([0.0, 0.0, 4.5], [0.0, 1.0, 0.0], 5.0, &none).unwrap().unwrap().distance,
                   0.0);
        // Having looked before the first step does not spoil it.
        run(&mut w, 200);
        assert!((place(&w, b).z - 0.5).abs() < 0.01);
        w.remove(b).unwrap();
        assert_eq!(down(&mut w, &none), Some((ground, 10.0)));
        let c = w.add_ball(0.5, &at(0.0, 0.0, 3.0)).unwrap();
        assert_eq!(down(&mut w, &none), Some((c, 6.5)));
        assert_eq!(w.ray([0.0, 0.0, 10.0], [0.0, 0.0, -1.0], 6.0, &none).unwrap(), None);
    }

    #[test]
    fn pushes_and_blasts() {
        let mut w = world();
        let b = w.add_box([0.1, 0.1, 0.1], &at(0.0, 0.0, 5.0)).unwrap();
        assert!((w.mass(b).unwrap() - 1.0).abs() < 1e-4);
        w.push(b, [2.0, 0.0, 0.0], None).unwrap();
        assert!((w.velocity(b).unwrap()[0] - 2.0).abs() < 1e-4);
        w.push(b, [0.0, 1.0, 0.0], Some([0.05, 0.0, 5.0])).unwrap();
        let v = w.velocity(b).unwrap();
        assert!((v[1] - 1.0).abs() < 1e-4 && (v[5] - 30.0).abs() < 0.1, "{v:?}");
        let c = w.add_ball(0.1, &at(0.0, 3.0, 5.0)).unwrap();
        w.set_velocity(b, Some([0.0; 3]), Some([0.0; 3])).unwrap();
        assert_eq!(w.blast([0.0, -1.0, 5.0], 2.0, 10.0).unwrap(), 1);
        assert!((w.velocity(b).unwrap()[1] - 5.0).abs() < 1e-4);
        assert_eq!(w.velocity(c).unwrap(), [0.0; 6]);
        // From its very centre: up.
        assert_eq!(w.blast([0.0, 3.0, 5.0], 1.0, 4.0).unwrap(), 1);
        assert!((w.velocity(c).unwrap()[2] - 4.0).abs() < 1e-4);
    }

    #[test]
    fn a_leaning_post_still_falls() {
        // Barely past its balance: slow at first, and must not fall asleep.
        for past in [0.01, 0.03] {
            let mut w = world();
            w.add_static(&floor(5.0, 2, false), 0.6, 0.0).unwrap();
            let (l, h) = (0.2f64, 2.0f64);
            let a = (l / h).atan() + past;
            let r = l.hypot(h) / 2.0;
            let mut s = at(r * past.sin(), 0.0, r * past.cos());
            (s.matrix[0][0], s.matrix[0][2]) = (a.cos(), a.sin());
            (s.matrix[2][0], s.matrix[2][2]) = (-a.sin(), a.cos());
            let post = w.add_box([l, l, h], &s).unwrap();
            run(&mut w, 400);
            assert!(place(&w, post).z < 0.2, "{past}: {}", place(&w, post));
        }
    }

    #[test]
    fn wrong_things_are_refused() {
        let mut w = world();
        let nan = f64::NAN;
        let s = Spec::default();
        for e in [w.add_box([1.0, 0.0, 1.0], &s), w.add_box([1.0, nan, 1.0], &s),
                  w.add_ball(-1.0, &s), w.add_ball(1e-30, &s), w.add_ball(f64::INFINITY, &s),
                  w.add_capsule(1.0, 1.5, &s), w.add_cylinder(0.0, 1.0, &s),
                  w.add_static(&[], 0.6, 0.0), w.add_static(&[0.0; 9], 0.6, 0.0),
                  w.add_static(&[nan; 18], 0.6, 0.0),
                  w.add_hull(&[0.0; 30], &s), w.add_hull(&[1.0, 2.0, 3.0], &s),
                  w.add_hull(&[0., 0., 0., 1., 0., 0., 1., 1., 0., 0., 1., 0.], &s),
                  w.add_hull(&[nan; 12], &s),
                  w.add_ball(1.0, &Spec { density: 0.0, ..s.clone() }),
                  w.add_ball(1.0, &Spec { friction: -1.0, ..s.clone() }),
                  w.add_ball(1.0, &Spec { bounce: 2.0, ..s.clone() }),
                  w.add_ball(1.0, &at(1e30, 0.0, 0.0)), w.add_ball(1.0, &at(nan, 0.0, 0.0)),
                  w.hinge(None, None, [0.0; 3], [1.0, 0.0, 0.0], None, None),
                  w.hinge(Some(1), None, [0.0; 3], [1.0, 0.0, 0.0], None, None)] {
            assert!(matches!(e, Err(Error::Value(_))), "{e:?}");
        }
        let mut scaled = at(0.0, 0.0, 0.0);
        scaled.matrix[0][0] = 2.0;
        let mut mirror = at(0.0, 0.0, 0.0);
        mirror.matrix[0][0] = -1.0;
        assert!(w.add_ball(1.0, &scaled).is_err() && w.add_ball(1.0, &mirror).is_err());
        assert_eq!(w.len(), 0);
        assert_eq!(w.sim.bodies.len(), 0);
        let a = w.add_capsule(0.5, 1.0, &s).unwrap();
        assert!(w.hinge(Some(a), Some(a), [0.0; 3], [1.0, 0.0, 0.0], None, None).is_err());
        assert!(w.hinge(Some(a), None, [0.0; 3], [0.0; 3], None, None).is_err());
        w.remove(a).unwrap();
        assert!(w.remove(a).is_err() && w.pose(a).is_err() && w.sleeping(a).is_err()
                && w.push(a, [1.0; 3], None).is_err() && w.velocity(a).is_err());
        let b = w.add_ball(1.0, &s).unwrap();
        assert!(b != a && w.remove_joint(b).is_err() && w.remove_joint(999).is_err());
        run(&mut w, 2);
    }

    #[test]
    fn a_body_gone_wrong_is_let_go() {
        let mut w = world();
        let (a, b) = (w.add_ball(0.5, &at(1.0, 2.0, 3.0)).unwrap(),
                      w.add_ball(0.5, &at(5.0, 2.0, 3.0)).unwrap());
        run(&mut w, 1);
        let before = w.pose(a).unwrap();
        // Finite in double precision, infinite in single.
        let h = w.slots[&a].body;
        w.sim.bodies[h].set_linvel(rp::Vector::splat(f32::NAN), true);
        run(&mut w, 2);
        assert_eq!(w.len(), 1);
        assert_eq!(w.pose(a).unwrap(), before);
        assert!(w.sleeping(a).unwrap() && w.velocity(a).is_err() && w.velocity(b).is_ok());
        w.remove(a).unwrap();
        assert!(w.pose(a).is_err());
        // The largest numbers it takes do no harm.
        w.push(b, [1e300, -1e300, 1e300], Some([1e300; 3])).unwrap();
        run(&mut w, 5);
        assert!(w.pose(b).unwrap().iter().flatten().all(|x| x.is_finite()));
    }

    #[test]
    fn a_panic_is_an_error() {
        let mut w = world();
        let e = w.run(|_| panic!("on purpose"));
        assert!(matches!(e, Err(Error::Broken(_))));
        assert!(matches!(w.step(STEP), Err(Error::Broken(_))));
        assert!(matches!(w.add_ball(1.0, &Spec::default()), Err(Error::Broken(_))));
    }

    /// A rolling ground of 2 n² triangles, 60 m wide.
    fn hills(n: usize) -> Vec<f64> {
        let p = |i: usize, j: usize| {
            let (x, y) = (i as f64 * 60.0 / n as f64 - 30.0, j as f64 * 60.0 / n as f64 - 30.0);
            DVec3::new(x, y, (x * 0.4).sin() * (y * 0.3).cos())
        };
        let mut out = Vec::with_capacity(18 * n * n);
        for i in 0..n {
            for j in 0..n {
                let q = [p(i, j), p(i + 1, j), p(i + 1, j + 1), p(i, j + 1)];
                for c in [q[0], q[1], q[2], q[0], q[2], q[3]] {
                    out.extend(c.to_array());
                }
            }
        }
        out
    }

    /// `cargo test --release physics::tests::timing -- --ignored --nocapture`.
    #[test]
    #[ignore]
    fn timing() {
        for tris in [100_000.0f64, 1_000_000.0] {
            let h = hills((tris / 2.0).sqrt().ceil() as usize);
            let t = std::time::Instant::now();
            let mut w = world();
            w.add_static(&h, 0.6, 0.0).unwrap();
            println!("{} triangles built in {:.0} ms", h.len() / 9,
                     t.elapsed().as_secs_f64() * 1e3);
            let t = std::time::Instant::now();
            w.step(STEP).unwrap();
            println!("first step {:.1} ms", t.elapsed().as_secs_f64() * 1e3);
            if tris > 2e5 {
                break;
            }
            for (pile, n) in [false, true].into_iter()
                .flat_map(|p| [500, 1000, 2000, 4000].map(|n| (p, n))) {
                let mut w = world();
                w.add_static(&h, 0.6, 0.0).unwrap();
                let side = if pile { 8 } else { (n as f64 / 5.0).sqrt().ceil() as usize };
                for k in 0..n {
                    let (i, j, l) = (k % side, k / side % side, k / side / side);
                    let g = if pile { 0.4 } else { 0.8 };
                    let (i, j) = (i as f64 - side as f64 / 2.0, j as f64 - side as f64 / 2.0);
                    w.add_box([0.3; 3], &at(i * g + 0.05 * (l % 3) as f64, j * g,
                                            2.0 + 0.4 * l as f64)).unwrap();
                }
                let mut ms = Vec::new();
                for _ in 0..600 {
                    let t = std::time::Instant::now();
                    w.step(STEP).unwrap();
                    ms.push(t.elapsed().as_secs_f64() * 1e3);
                }
                let awake = w.slots.keys().filter(|i| !w.sleeping(**i).unwrap()).count();
                let mean = ms.iter().sum::<f64>() / ms.len() as f64;
                ms.sort_by(f64::total_cmp);
                println!("{n} boxes, pile {pile}: mean {mean:.2} p95 {:.2} worst {:.2} ms, \
                          {awake} awake at the end", ms[570], ms[599]);
            }
        }
    }
}
