# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Section planes and saved scenes as drawing cameras in the IFC export.

Bonsai (BlenderBIM) keeps each drawing as an ``IfcAnnotation`` whose
ObjectType is ``DRAWING``: the annotation's placement is the camera (local
+Z points toward the viewer, the view looks down -Z), its Body is the view
box (an extruded rectangle going ``depth`` metres away from the viewer) and
``EPset_Drawing.TargetView`` says what kind of drawing it is. Writing the
model's section planes and saved scenes the same way lets Bonsai and other
tools that read that convention (2D documentation tools, for instance) open
them as ready-made plans, sections and views of the model.

A section plane hides its normal's side, so the viewer stands on that side
and looks toward -normal: the camera's +Z is the plane's normal. A saved
scene's camera looks from its eye to its target, so +Z points from the
target to the eye. Perspective scenes are written as parallel views (the
convention has no perspective camera box).
"""
from __future__ import annotations

import math

#: The pset Bonsai reads a drawing's type from.
_PSET = "EPset_Drawing"
_MARGIN = 1.0          # metres around the model in the view box
_VERTICAL = 0.999      # |cos| above which a direction counts as vertical
_LEVEL = 0.001         # |sin| below which a scene counts as level


def _unit(v):
    n = math.sqrt(sum(c * c for c in v))
    return tuple(c / n for c in v) if n > 1e-12 else None


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0])


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def camera_axes(zdir):
    """(xdir, ydir, zdir) of a camera whose +Z is ``zdir``: X is the
    screen's right, Y its up. Up is world +Z unless the view is vertical,
    when world X is the screen's right (north up in a plan)."""
    z = _unit(zdir)
    if z is None:
        return None
    if abs(z[2]) >= _VERTICAL:
        x = (1.0, 0.0, 0.0) if z[2] > 0 else (-1.0, 0.0, 0.0)
        y = _cross(z, x)
    else:
        x = _unit(_cross((0.0, 0.0, 1.0), z))
        y = _cross(z, x)
    return x, _unit(y), z


def model_bounds(faces_per_object):
    """((xmin, ymin, zmin), (xmax, ymax, zmax)) of every face vertex, or
    ``None`` when there is none."""
    lo = [math.inf] * 3
    hi = [-math.inf] * 3
    for faces in faces_per_object:
        for f in faces:
            for v in f.loop:
                p = v.position
                for i, c in enumerate((p.x(), p.y(), p.z())):
                    lo[i] = min(lo[i], c)
                    hi[i] = max(hi[i], c)
    if lo[0] == math.inf:
        return None
    return tuple(lo), tuple(hi)


def _corners(bounds):
    (x0, y0, z0), (x1, y1, z1) = bounds
    return [(x, y, z) for x in (x0, x1) for y in (y0, y1) for z in (z0, z1)]


def view_box(origin, axes, bounds):
    """(u0, v0, u1, v1, depth) of the box, in the camera's own axes, that
    holds the whole model seen from ``origin``, plus a margin."""
    x, y, z = axes
    us, vs, ds = [], [], []
    for c in _corners(bounds):
        d = (c[0] - origin[0], c[1] - origin[1], c[2] - origin[2])
        us.append(_dot(d, x))
        vs.append(_dot(d, y))
        ds.append(-_dot(d, z))
    depth = max(max(ds) + _MARGIN, 0.1)
    return (min(us) - _MARGIN, min(vs) - _MARGIN,
            max(us) + _MARGIN, max(vs) + _MARGIN, depth)


def section_cameras(scene, bounds):
    """One camera per section plane: dicts with name, key, origin, axes,
    box and target view."""
    out = []
    for sp in getattr(scene, "section_planes", []) or []:
        n = (sp.normal.x(), sp.normal.y(), sp.normal.z())
        axes = camera_axes(n)
        if axes is None:
            continue
        origin = (sp.point.x(), sp.point.y(), sp.point.z())
        if abs(axes[2][2]) >= _VERTICAL:
            target = "PLAN_VIEW" if axes[2][2] > 0 else "REFLECTED_PLAN_VIEW"
        else:
            target = "SECTION_VIEW"
        name = sp.name or (f"Section {sp.symbol}" if getattr(sp, "symbol", None)
                           else "Section")
        out.append({"name": name, "key": ("drawing-section", sp.uid),
                    "origin": origin, "axes": axes,
                    "box": view_box(origin, axes, bounds), "target": target})
    return out


def scene_cameras(scene, bounds):
    """One camera per saved scene (core.saved_views.SavedView), looking from
    its eye toward its target, placed just outside the model."""
    out = []
    (x0, y0, z0), (x1, y1, z1) = bounds
    centre = ((x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2)
    radius = math.dist((x0, y0, z0), (x1, y1, z1)) / 2
    seen = {}
    for view in getattr(scene, "saved_views", []) or []:
        cp, sp_ = math.cos(view.pitch), math.sin(view.pitch)
        zdir = (cp * math.cos(view.yaw), cp * math.sin(view.yaw), sp_)
        axes = camera_axes(zdir)
        if axes is None:
            continue
        z = axes[2]
        # the camera sits on the model's side the scene looks from
        origin = tuple(centre[i] + z[i] * (radius + _MARGIN) for i in range(3))
        if abs(z[2]) >= _VERTICAL:
            target = "PLAN_VIEW" if z[2] > 0 else "REFLECTED_PLAN_VIEW"
        elif abs(z[2]) <= _LEVEL:
            target = "ELEVATION_VIEW"
        else:
            target = "MODEL_VIEW"
        name = view.name or "Scene"
        count = seen.get(name, 0)
        seen[name] = count + 1
        key = ("drawing-scene", name) if not count else ("drawing-scene", name, count)
        out.append({"name": name, "key": key, "origin": origin, "axes": axes,
                    "box": view_box(origin, axes, bounds), "target": target})
    return out


def write_drawings(w, scene, faces_per_object, context_id, guid, schema="IFC4"):
    """Write the scene's section planes and saved scenes as Bonsai-style
    drawing annotations. Returns how many were written."""
    from formats.ifc import _f, _properties, _s

    bounds = model_bounds(faces_per_object)
    if bounds is None:
        return 0
    cameras = section_cameras(scene, bounds) + scene_cameras(scene, bounds)
    for cam in cameras:
        x, _y, z = cam["axes"]
        u0, v0, u1, v1, depth = cam["box"]
        o = cam["origin"]
        point = w.add("IFCCARTESIANPOINT", f"({_f(o[0])},{_f(o[1])},{_f(o[2])})")
        axis = w.add("IFCDIRECTION", f"({_f(z[0])},{_f(z[1])},{_f(z[2])})")
        ref = w.add("IFCDIRECTION", f"({_f(x[0])},{_f(x[1])},{_f(x[2])})")
        place3d = w.add("IFCAXIS2PLACEMENT3D", f"#{point}", f"#{axis}", f"#{ref}")
        placement = w.add("IFCLOCALPLACEMENT", "$", f"#{place3d}")
        # the view box: the rectangle on the camera plane, pushed away
        # from the viewer (-Z) by the view depth
        centre = w.add("IFCCARTESIANPOINT", f"({_f((u0 + u1) / 2)},{_f((v0 + v1) / 2)})")
        place2d = w.add("IFCAXIS2PLACEMENT2D", f"#{centre}", "$")
        profile = w.add("IFCRECTANGLEPROFILEDEF", ".AREA.", "$", f"#{place2d}",
                        _f(u1 - u0), _f(v1 - v0))
        solid_origin = w.add("IFCCARTESIANPOINT", "(0.,0.,0.)")
        solid_place = w.add("IFCAXIS2PLACEMENT3D", f"#{solid_origin}", "$", "$")
        away = w.add("IFCDIRECTION", "(0.,0.,-1.)")
        solid = w.add("IFCEXTRUDEDAREASOLID", f"#{profile}", f"#{solid_place}",
                      f"#{away}", _f(depth))
        rep = w.add("IFCSHAPEREPRESENTATION", f"#{context_id}", "'Body'",
                    "'SweptSolid'", f"(#{solid})")
        shape = w.add("IFCPRODUCTDEFINITIONSHAPE", "$", "$", f"(#{rep})")
        gid = guid(*cam["key"])
        attrs = [_s(gid), "$", _s(cam["name"]), "$", "'DRAWING'",
                 f"#{placement}", f"#{shape}"]
        if schema == "IFC4X3_ADD2":
            attrs.append(".USERDEFINED.")
        annotation = w.add("IFCANNOTATION", *attrs)
        _properties(w, annotation, guid, gid,
                    [(_PSET, "TargetView", "IfcLabel", cam["target"])])
    return len(cameras)
