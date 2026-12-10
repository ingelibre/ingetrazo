#version 330 core
layout(lines) in;
#ifdef HAND_DRAWN
// Hand-drawn edges (views/edge_renderer.py compiles this source a second
// time with HAND_DRAWN defined, used only by styles that ask for it): each
// edge is a strip of up to HAND_PIECES bent pieces. Ruled edges keep the
// plain one-quad program — a geometry shader that only MAY emit more
// vertices is slower for every edge, even when it emits four.
// 2 * (HAND_PIECES + 1) vertices times the outputs (seven clip distances
// among them) stay within the 1024 components every GL 3.3 driver allows.
#define HAND_PIECES 11
layout(triangle_strip, max_vertices=24) out;
#else
layout(triangle_strip, max_vertices=4) out;
#endif
in EdgeVertex {
    vec3 world;
    vec3 normal0;
    vec3 normal1;
    vec3 color;
    vec3 info;
    vec4 dash0;
    vec4 dash1;
    vec3 layer_color;
    vec3 linetype_color;
} edge[];
uniform vec2 u_viewport;
uniform vec3 u_eye;
uniform vec3 u_forward;
// The way the picture projects: u_forward but in an oblique view (#1257).
uniform vec3 u_sight;
uniform int u_perspective;
uniform int u_edges;
uniform int u_profiles;
uniform float u_profile_width;
uniform int u_profile_cap;
uniform float u_depth_width;
uniform float u_depth_near;
uniform float u_depth_range;
uniform float u_extension;
uniform float u_endpoint;
uniform int u_endpoint_type;
uniform float u_endpoint_size;
uniform int u_marker_pass;
uniform float u_scale;
uniform int u_color_mode;
uniform vec3 u_color;
// «Layer line»: line types drawn with their pattern and their own colour.
uniform int u_dashes;
uniform vec3 u_axis0;
uniform vec3 u_axis1;
uniform vec3 u_axis2;
// The section plane and the six faces of the section box, as in basic.vert.
uniform vec4 u_clip_planes[7];
uniform mat4 u_plane_to_clip;
uniform int u_clip_count;
uniform vec4 u_style_ground_clip;
out float g_ground_distance;
uniform int u_hidden;
#ifdef HAND_DRAWN
// How far a stroke strays from its line, in logical pixels; the hand
// (0 sketch, 1 technical); which pass (1 = the sketch's lighter second one).
uniform float u_hand;
uniform int u_hand_mode;
uniform int u_hand_pass;
#endif
noperspective out vec2 g_pixel;
flat out float g_length;
flat out vec2 g_width;
flat out vec3 g_color;
flat out vec3 g_info;
flat out vec4 g_dash0;
flat out vec4 g_dash1;
flat out vec2 g_caps;
flat out vec2 g_limits;
flat out int g_cap;
flat out vec2 g_depth_side;
flat out vec2 g_depth_along;
#ifdef HAND_DRAWN
noperspective out float g_bend;
#endif
float line_length;
vec2 line_width;
vec3 line_color;
vec2 plane_slope0;
vec2 plane_slope1;
vec2 line_caps;
vec2 line_limits;
int line_cap;
vec2 depth_side;
vec2 depth_along;
float line_depth_start;
float line_depth_step;
#ifdef HAND_DRAWN
float line_bend = 0.0;
#endif

vec2 plane_slope(vec3 normal, vec3 world) {
    vec4 plane = u_plane_to_clip * vec4(normal, -dot(normal, world));
    return abs(plane.z) > 1e-8 ? -plane.xy / plane.z : vec2(0.0);
}

bool clip_segment(inout vec4 a, inout vec4 b, inout vec3 wa, inout vec3 wb,
                  float da, float db, inout bvec2 cut) {
    if (da < 0.0 && db < 0.0) return false;
    if (da < 0.0) {
        float t = da / (da - db);
        a = mix(a, b, t); wa = mix(wa, wb, t); cut.x = true;
    } else if (db < 0.0) {
        float t = db / (db - da);
        b = mix(b, a, t); wb = mix(wb, wa, t); cut.y = true;
    }
    return true;
}

void corner(vec4 center, vec3 world, vec2 shift, float along, float side) {
    g_ground_distance = dot(vec4(world, 1.0), u_style_ground_clip);
    gl_Position = center + vec4(shift * 2.0 / u_viewport * center.w, 0.0, 0.0);
    if (u_marker_pass == 0) {
        // Expanded XY corners must extrapolate the line's depth as well.
        // Keeping the old endpoint Z compresses the depth slope over the
        // longer quad and lets adjacent faces cut translucent blocks into it.
        gl_Position.z = (line_depth_start + along * line_depth_step) * center.w;
    }
    // The segment is already cut below; the planes the frame leaves enabled
    // need a value each, or what they clip is undefined.
    gl_ClipDistance[0] = 1.0;
    gl_ClipDistance[1] = 1.0;
    gl_ClipDistance[2] = 1.0;
    gl_ClipDistance[3] = 1.0;
    gl_ClipDistance[4] = 1.0;
    gl_ClipDistance[5] = 1.0;
    gl_ClipDistance[6] = 1.0;
    g_pixel = vec2(along, side);
    g_length = line_length;
    g_width = line_width;
    g_color = line_color;
    g_info = edge[0].info;
    g_dash0 = edge[0].dash0;
    g_dash1 = edge[0].dash1;
    g_caps = line_caps;
    g_limits = line_limits;
    g_cap = line_cap;
    g_depth_side = depth_side;
    g_depth_along = depth_along;
#ifdef HAND_DRAWN
    g_bend = line_bend;
#endif
    EmitVertex();
}

// The colour a layer gives an edge (-1: none, the style's), and the one its
// line type inks it with (a membrane red). With «Layer line» on, a line
// type's own colour wins in every colour mode; By layer takes the layer's.
vec3 layer_ink(vec3 color) {
    if (u_dashes == 1 && edge[0].linetype_color.x >= 0.0) return edge[0].linetype_color;
    if (u_color_mode == 3) return edge[0].layer_color.x >= 0.0 ? edge[0].layer_color : u_color;
    return color;
}

#ifdef HAND_DRAWN
// Freehand strokes, after the hand-drawn model of the Croquis extension by
// Victor Crespo (GPL-3.0-or-later, github.com/vicc3d/croquis-ingetrazo),
// rewritten for a live view. Two hands:
// - sketch: an architect's sketch — a confident line that bows a little,
//   drifts a hair off its far point and barely wavers, runs well past its
//   ends, and is now and then gone over again;
// - technical: ink drawn along a ruler — straight, with only a trace of the
//   hand, and a short run past each corner.
// Everything random comes from the edge's world ends, so each edge keeps
// its own stroke while the camera moves.
uint hand_hash(uint x) {
    x ^= x >> 16; x *= 0x7feb352du;
    x ^= x >> 15; x *= 0x846ca68bu;
    x ^= x >> 16;
    return x;
}

uint hand_seed(vec3 p, vec3 q) {
    uvec3 u = floatBitsToUint(p), v = floatBitsToUint(q);
    uint h = hand_hash(u.x);
    h = hand_hash(h ^ u.y); h = hand_hash(h ^ u.z);
    h = hand_hash(h ^ v.x); h = hand_hash(h ^ v.y); h = hand_hash(h ^ v.z);
    return h;
}

// A number in [0, 1) for the k-th draw of an edge.
float hand_random(uint seed, uint k) {
    return float(hand_hash(seed ^ (k * 0x9e3779b9u)) >> 8) / 16777216.0;
}

// Sideways offset, in framebuffer pixels, of the stroke at u (0 at the
// stroke's first end, 1 at its last).
float hand_offset(uint seed, float amount, float len, float u) {
    bool technical = u_hand_mode == 1;
    bool loose = u_hand_mode == 2;
    float bow = (2.0 * hand_random(seed, 3u) - 1.0) * amount
        * (technical ? 0.25 : (loose ? min(1.3, 0.6 + len / 600.0)
                                     : min(1.0, 0.45 + len / 800.0)));
    float drift = (2.0 * hand_random(seed, 4u) - 1.0) * amount
        * (technical ? 0.15 : (loose ? 0.5 : 0.35));
    float f1 = mix(1.0, 1.8, hand_random(seed, 5u));
    float f2 = mix(2.5, 3.5, hand_random(seed, 6u));
    float p1 = 6.2831853 * hand_random(seed, 7u);
    float p2 = 6.2831853 * hand_random(seed, 8u);
    // The second pass sits clearly beside the first: half to a whole
    // amount away, to either side.
    float side = hand_random(seed, 12u) < 0.5 ? -1.0 : 1.0;
    float shift = u_hand_pass == 1 ? side * amount * mix(0.5, 1.0, hand_random(seed, 9u)) : 0.0;
    return bow * sin(3.14159265 * u) + drift * (u - 0.5) + shift
         + amount * (technical ? 0.03 : (loose ? 0.2 : 0.12)) * sin(6.2831853 * f1 * u + p1)
         + amount * (technical ? 0.0 : (loose ? 0.08 : 0.05)) * sin(6.2831853 * f2 * u + p2);
}
#endif

void main() {
    vec4 a = gl_in[0].gl_Position, b = gl_in[1].gl_Position;
    vec3 wa = edge[0].world, wb = edge[1].world;
    if (u_marker_pass == 1) {
        if (a.w <= 1e-7 || a.z + a.w < 0.0) return;
        for (int i = 0; i < u_clip_count; ++i)
            if (dot(vec4(wa, 1.0), u_clip_planes[i]) < 0.0) return;
        float r = u_endpoint_size * u_scale * 0.5 + 0.5;
        line_length = 1.0; line_width = vec2(1.0);
        line_limits = vec2(0.0); line_caps = vec2(0.0); line_cap = 0;
        depth_along = vec2(edge[0].dash0.x);
        depth_side = vec2(edge[0].dash0.y);
        line_color = u_color;
        if ((u_color_mode == 1 || (u_color_mode == 2 && u_hidden == 0))
                && edge[0].color.x >= 0.0) line_color = edge[0].color;
        line_color = layer_ink(line_color);
        // Marker quads use screen axes, independent of each branch's angle.
        corner(a, wa, vec2(-r, -r), -r, -r);
        corner(a, wa, vec2(-r, r), -r, r);
        corner(a, wa, vec2(r, -r), r, -r);
        corner(a, wa, vec2(r, r), r, r);
        EndPrimitive();
        return;
    }
    vec3 direction = wb - wa;
    plane_slope0 = plane_slope(edge[0].normal0, wa);
    plane_slope1 = plane_slope(edge[0].normal1, wa);
    vec3 toward = u_perspective == 1 ? u_eye - (wa + wb) * 0.5 : -u_sight;
    bool profile = edge[0].info.y > 0.5
        || dot(edge[0].normal0, toward) * dot(edge[0].normal1, toward) < 0.0;
    if (edge[0].info.x > 0.5 && !(u_profiles == 1 && profile)) return;
    if (u_edges == 0 && !(u_profiles == 1 && profile)) return;
    bvec2 cut = bvec2(false);
    for (int i = 0; i < u_clip_count; ++i)
        if (!clip_segment(a, b, wa, wb, dot(vec4(wa, 1.0), u_clip_planes[i]),
                          dot(vec4(wb, 1.0), u_clip_planes[i]), cut)) return;
    if (!clip_segment(a, b, wa, wb, a.z + a.w, b.z + b.w, cut)) return;
    if (a.w <= 1e-7 || b.w <= 1e-7) return;
    line_caps = vec2(cut.x ? 0.0 : 1.0, cut.y ? 0.0 : 1.0);
    vec2 delta = (b.xy / b.w - a.xy / a.w) * u_viewport * 0.5;
    float len = length(delta);
    if (len < 1e-4) return;
    line_depth_start = a.z / a.w;
    line_depth_step = (b.z / b.w - line_depth_start) / len;
    vec2 tangent = delta / len, normal = vec2(-tangent.y, tangent.x);
    depth_side = vec2(dot(plane_slope0, normal * 2.0 / u_viewport),
                      dot(plane_slope1, normal * 2.0 / u_viewport));
    depth_along = vec2(dot(plane_slope0, tangent * 2.0 / u_viewport),
                       dot(plane_slope1, tangent * 2.0 / u_viewport));
    float base = u_profiles == 1 && profile ? u_profile_width : 1.0;
    vec2 depth = vec2(dot(wa - u_eye, u_forward), dot(wb - u_eye, u_forward));
    vec2 widths = max(vec2(base), mix(vec2(1.0), vec2(max(1.0, u_depth_width)),
        clamp(vec2(1.0) - (depth - u_depth_near) / max(u_depth_range, 1e-4), 0.0, 1.0))) * u_scale;
    float before = cut.x ? 0.0 : u_extension * u_scale;
    float after = cut.y ? 0.0 : u_extension * u_scale;
#ifdef HAND_DRAWN
    uint edge_seed = hand_seed(wa, wb);
    // A hand goes over some lines again, not all: about two in three.
    // The loose hand goes over its lines more often.
    if (u_hand_pass == 1 && hand_random(edge_seed, 13u) > (u_hand_mode == 2 ? 0.85 : 0.65)) return;
    uint seed = edge_seed ^ (u_hand_pass == 1 ? 0x68e31da4u : 0u);
    // Short lines stray less: a hand draws a tick steadily.
    float hand = u_hand * u_scale * clamp(len / (10.0 * u_hand * u_scale), 0.25, 1.0);
    // How far the hand runs past each end is the style's Edge extensions:
    // off, the strokes end at their points (a clean detail drawing); on,
    // the length is the most each end runs past (or, negative, falls
    // short), a different share of it at each end, never past half the
    // line. An end cut by the screen or a section stays put.
    float reach = u_extension * u_scale;
    if (reach > 0.0) reach = min(reach, 0.5 * len + u_hand * u_scale);
    before = cut.x ? 0.0 : reach * mix(0.35, 1.0, hand_random(seed, 1u));
    after = cut.y ? 0.0 : reach * mix(0.35, 1.0, hand_random(seed, 2u));
    if (u_hand_mode == 2) {
        // Loose: each line a weight of its own, from a light touch to a
        // firm one.
        widths *= mix(0.55, 1.6, hand_random(edge_seed, 14u));
    }
    if (u_hand_pass == 1) {
        // The second pass starts a little in or runs a little less far.
        if (!cut.x && hand_random(seed, 3u) < 0.5) before -= 0.22 * len * hand_random(seed, 10u);
        if (!cut.y && hand_random(seed, 4u) < 0.5) after -= 0.22 * len * hand_random(seed, 11u);
        widths *= 0.8;
    }
#endif
    // A retraction that consumes a short segment hides it, never reverses it.
    if (len + before + after <= 1e-4) return;
    line_cap = u_profiles == 1 && profile ? u_profile_cap : 0;
    line_limits = vec2(-before, len + after);
    if (line_cap >= 2) {
        float inset = line_cap == 2 ? 2.0 * u_scale : 0.0;
        if (!cut.x) line_limits.x -= max(0.0, widths.x * 0.5 - inset);
        if (!cut.y) line_limits.y += max(0.0, widths.y * 0.5 - inset);
    }
    float radius = max(widths.x, widths.y) * 0.5;
    if (u_endpoint > 0.0 && u_endpoint_type == 0) radius += u_scale;
    radius += 0.5;
    before = -line_limits.x + 0.5;
    after = line_limits.y - len + 0.5;
    line_length = len; line_width = widths;
    line_color = u_color;
    if (u_color_mode == 1 && edge[0].color.x >= 0.0) line_color = edge[0].color;
    if (u_color_mode == 2 && u_hidden == 0) {
        vec3 d = normalize(direction);
        if (abs(dot(d, u_axis0)) >= 0.999999) line_color = vec3(0.85, 0.20, 0.20);
        else if (abs(dot(d, u_axis1)) >= 0.999999) line_color = vec3(0.20, 0.65, 0.25);
        else if (abs(dot(d, u_axis2)) >= 0.999999) line_color = vec3(0.20, 0.35, 0.90);
    }
    line_color = layer_ink(line_color);
#ifdef HAND_DRAWN
    // The bent strip: pieces of about 8 px along the whole stroke. A point
    // at screen fraction t of the segment sits at clip fraction s of it.
    float total = len + before + after;
    int pieces = clamp(int(ceil(total / (8.0 * u_scale))), 1, HAND_PIECES);
    // Loose: a long line may be broken where the pen was lifted — after
    // piece ``lift``, a gap of a few pixels.
    int lift = -1;
    float lift_px = 0.0;
    if (u_hand_mode == 2 && len > 140.0 * u_scale && pieces >= 6
            && hand_random(seed, 15u) < 0.45) {
        lift = 2 + int(hand_random(seed, 16u) * float(pieces - 4));
        lift_px = mix(6.0, 14.0, hand_random(seed, 17u)) * u_scale;
    }
    float lifted_at = 0.0;
    for (int i = 0; i <= HAND_PIECES; i++) {
        if (i > pieces) break;
        float u = float(i) / float(pieces);
        float along = -before + u * total;
        if (i == lift + 1) {
            // The stroke after the lift starts a little past it.
            EndPrimitive();
            along = min(along, lifted_at + lift_px);
            u = (along + before) / total;
        }
        if (i == lift) lifted_at = along;
        float t = clamp(along / len, 0.0, 1.0);
        float s = t * a.w / max((1.0 - t) * b.w + t * a.w, 1e-12);
        vec4 center = mix(a, b, s);
        vec3 world = mix(wa, wb, s);
        line_bend = hand_offset(seed, hand, len, u);
        vec2 base = tangent * (along - t * len) + normal * line_bend;
        corner(center, world, base - normal * radius, along, -radius);
        corner(center, world, base + normal * radius, along, radius);
    }
#else
    corner(a, wa, -tangent * before - normal * radius, -before, -radius);
    corner(a, wa, -tangent * before + normal * radius, -before, radius);
    corner(b, wb, tangent * after - normal * radius, len + after, -radius);
    corner(b, wb, tangent * after + normal * radius, len + after, radius);
#endif
    EndPrimitive();
}
