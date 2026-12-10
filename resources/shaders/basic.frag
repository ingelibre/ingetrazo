#version 330 core

uniform vec4 u_color;
uniform vec4 u_back_color;
uniform sampler2D u_tex;
uniform int u_use_texture;
uniform int u_use_vcolor;
// Uniform opacity of the current draw (1.0 = opaque pass). Translucent
// material runs (.skp trans with useTrans) draw last with this < 1.
uniform float u_opacity;
// Styles can display materials as opaque without changing their paint.
uniform int u_material_opaque;
// Independent style overlay, applied only around model face passes.
uniform float u_xray_opacity = 1.0;
// 1 while drawing face-me billboards: a HARD alpha cut at 0.5 instead of
// the Bayer dither below. Their mipmapped edge alpha would otherwise
// render as stipple dots around the figure; the dither stays for scene
// cutouts (fences, leaves), which need it to survive minification.
uniform int u_hard_cutout;
// Per-run diffuse shade for textured faces (colour faces bake it into
// their vertex colours) — 1.0 everywhere else (billboards, previews).
uniform float u_shade;
// While a group is open for editing, the model AROUND it is washed toward
// the background (the classic faded rest of model). A mix, not blending:
// the pass stays opaque and keeps writing depth, so the context still
// occludes itself. Drawing it translucent instead let every surface show
// through every other one and turned coplanar faces into colour speckle.
// 0 = untouched.
uniform float u_fade;
uniform vec3 u_fade_color;
// Linear distance fog along the camera's viewing axis. Start/end are absolute
// model distances measured from the eye, so the fog follows the camera and
// never depends on the scene bounds or the clipping-plane safety margin.
uniform int u_fog_enable;
uniform vec3 u_fog_eye;
uniform vec3 u_fog_forward;
// 1 = the distance is measured straight from the eye instead of along the
// viewing axis: a 360° panorama joins six views looking different ways, and
// only the distance from the eye is the same seen from all of them.
uniform int u_fog_radial;
uniform vec3 u_fog_color;
uniform float u_fog_start;
uniform float u_fog_end;
// Sun shadows: the light's view-projection, its packed-depth map (unit 1),
// how dark a shadowed fragment goes, and the depth-compare bias. Enabled
// only around the geometry passes — sky, overlays and previews stay unlit.
uniform int u_shadow_enable;
uniform int u_instance_no_receive;
flat in int v_shadow_flags;
uniform sampler2D u_shadow_map;
uniform mat4 u_light_vp;
// The face-me figures' shadow map (unit 2): same light matrix as the
// model's, redrawn when the camera turns them (views/viewport/shadows.py).
uniform sampler2D u_fig_shadow_map;
uniform int u_fig_shadow_enable;
uniform float u_shadow_dark;
uniform float u_shadow_bias;
// Soft sun shadows (#1281, Preferences): how fast the penumbra widens with
// the distance from what casts it (world width per world distance; 0 = the
// crisp map below), and the map's footprint in the world: x = metres across
// one map side, y = metres along the sun over the whole depth range.
uniform float u_shadow_soft;
uniform vec2 u_shadow_world;
// Unit vector toward the sun — with shadows on, faces are shaded BY THE SUN
// ("use sun for shading"): the per-fragment normal comes from
// screen derivatives of the world position (exact on flat faces, no vertex
// data needed), oriented toward the viewer so the VISIBLE side is judged.
uniform vec3 u_sun_dir;
// 1 while drawing the ground-shadow catcher: instead of a coloured surface
// it outputs ONLY the shadow, as translucent black — where the sun reaches
// it is fully transparent, so the plane has no visible shape or edges
// (the usual on-ground shadows are these same floating dark stains).
uniform int u_shadow_overlay;
// How the style draws cast shadows (Styles ▸ Faces): u_shadow_fill 0 the
// usual darkening, 1 hatched — slanted lines u_hatch_px apart over the
// face's own light, as in a sketch — 2 hatched by hand, in uneven
// strokes, 3 a scribble; u_shadow_outline_px > 0 also draws the
// shadow's edge as a line that wide. Both in u_shadow_ink (the style's
// shadow colour, or the edge colour); u_shadow_tint is the colour the shade
// itself darkens towards (black unless the style picks one); u_stroke_px is
// one logical pixel in framebuffer pixels.
uniform int u_shadow_fill;
uniform float u_hatch_px;
uniform float u_shadow_outline_px;
uniform vec3 u_shadow_ink;
uniform vec3 u_shadow_tint;
uniform float u_stroke_px;
// The shadow lines: the hatching's direction (unit, framebuffer pixels, y
// up) and width, and the line type both the hatching and the outline are
// drawn with: up to eight dash, gap… lengths in framebuffer pixels.
uniform vec2 u_hatch_dir;
uniform float u_hatch_width_px;
uniform float u_shadow_dash[8];
uniform int u_shadow_dash_count;
// View ▸ Hidden Objects / Hidden Geometry: hidden things are
// drawn as a see-through screen-space GRID (1 = faces: a 1 px line every
// 4 px each way) or DOTTED (2 = edges). Fragments off the pattern are
// discarded, so what lies behind shows through the weave. 0 = off.
// 3 = SELECTED faces: an opaque 2x2 px dot every 6 px each way, so the
// face's own colour keeps showing between the dots and a selected face
// never reads as a tinted one (an orange wash over the blue-grey back
// looked like just another back face).
uniform int u_stipple;
// Back Edges (u_stipple 4): a dash measured ALONG the line from its
// provoking vertex, in window pixels — a screen pattern breaks on a
// diagonal (a line along x + y = const is all dash or all gap).
flat in vec4 v_line_clip;
uniform vec2 u_viewport_px;
uniform float u_dash_px;

in vec2 v_uv;
in vec3 v_color;
in vec3 v_world;
// The display ground's half-space clips in basic.vert (gl_ClipDistance[7]).
uniform int u_screen_image;
in vec3 v_local;
// Instanced component pass (#482): face colours and texture shades were
// baked from the PROTOTYPE's normals against the fixed world light, so a
// rotated copy kept the light of the unrotated one. With this on, the
// baked tone is scaled by the light of the face as placed over the light
// of the face as baked — the same 0.62..1.0 matte law as the bake
// (Viewport._shade_factor), unquantised so neighbouring pixels agree.
uniform int u_reshade;
uniform vec3 u_light_fixed;
// 1 while drawing the default backs of the shaded modes: the back colour
// takes the same matte light as the fronts' baked shade, so the inside of
// a sphere reads round instead of a flat disc (issue #873). Per pixel,
// from the face's plane — the back pass carries positions only.
uniform int u_back_shade;
// How the style lights the faces (Styles ▸ Faces ▸ Lighting, #606 #1273),
// set around the model's face passes only: 0 the fixed light the colours
// were baked with (as always), 1 a light from the camera — the face's
// angle to u_view_dir (unit, from the model toward the eye) with a floor
// of CAMERA_AMBIENT, so a face seen head-on shows its true colour — and
// 2 none: every face in its true colour. The bake is undone first: by
// u_shade on a texture, by the bake's own law on per-vertex colours, and
// on a plain colour when u_color_baked says it carries the bake.
uniform int u_light_mode;
uniform vec3 u_view_dir;
uniform int u_color_baked;
const float CAMERA_AMBIENT = 0.55;

out vec4 fragColor;

// The stored depth of the shadow map at ``uv`` (packed in RGB).
float shadow_depth(sampler2D m, vec2 uv) {
    vec3 e = texture(m, uv).rgb;
    return dot(e, vec3(1.0, 1.0 / 255.0, 1.0 / 65025.0));
}

// 32 points of a Poisson disc of radius 1; the first 16 spread as well on
// their own, for the blocker search.
const vec2 POISSON[32] = vec2[32](
    vec2(-0.6123, 0.3315), vec2(0.4211, -0.7346), vec2(0.8622, 0.3911),
    vec2(-0.1843, -0.9318), vec2(0.0897, 0.6214), vec2(-0.8915, -0.3426),
    vec2(0.5503, 0.0712), vec2(-0.3364, -0.3992), vec2(-0.0412, 0.0567),
    vec2(0.2938, 0.9348), vec2(-0.4621, 0.8506), vec2(0.9547, -0.2459),
    vec2(-0.9618, 0.1574), vec2(0.6845, -0.6432), vec2(0.2371, -0.3365),
    vec2(-0.6834, -0.7175), vec2(0.1528, 0.2896), vec2(-0.2531, 0.3608),
    vec2(0.6627, 0.6876), vec2(-0.7765, 0.6151), vec2(0.3917, 0.4954),
    vec2(-0.5398, -0.0745), vec2(0.0174, -0.6293), vec2(0.7614, -0.0124),
    vec2(-0.1287, 0.8634), vec2(0.4637, -0.4215), vec2(-0.3946, -0.8237),
    vec2(0.9265, 0.1287), vec2(-0.8213, -0.0567), vec2(0.1843, -0.9471),
    vec2(-0.2145, -0.1563), vec2(0.5638, 0.2964));

// Percentage-closer soft shadows: the blockers around the fragment say how
// far it lies behind them, and the penumbra widens with that distance —
// crisp where a wall meets the floor, soft at the far end of its shadow.
// Widths are worked out in the world, so the detail map of a settled view
// (#958) and an export's bigger map soften the same.
float soft_shadow_light(sampler2D m, vec3 uvz, vec2 grad, float bias,
                        vec2 texel) {
    // One turn of the disc per pixel: the samples' pattern does not band.
    float a = 6.2831853 * fract(52.9829189 * fract(
        dot(gl_FragCoord.xy, vec2(0.06711056, 0.00583715))));
    mat2 rot = mat2(cos(a), sin(a), -sin(a), cos(a));
    float per_uv = u_shadow_soft * u_shadow_world.y / u_shadow_world.x;
    // At most half a metre wide, in the world — not in texels, which an
    // export's bigger map or a settled view's detail map would shrink —
    // and never crisper than the PCF below.
    float least = 1.5 * texel.x;
    float most = max(0.5 / u_shadow_world.x, least);
    // Blocker search, as wide as the widest penumbra this point can get.
    float search = clamp(per_uv * uvz.z, least, most);
    float sum = 0.0;
    float n = 0.0;
    for (int i = 0; i < 16; i++) {
        vec2 off = rot * POISSON[i] * search;
        float d = shadow_depth(m, uvz.xy + off);
        if (d < uvz.z + dot(grad, off) - bias) {
            sum += d;
            n += 1.0;
        }
    }
    if (n == 0.0) {
        return 1.0;                       // nothing in front: in the sun
    }
    float pen = clamp(per_uv * (uvz.z - sum / n), least, most);
    float lit = 0.0;
    for (int i = 0; i < 32; i++) {
        vec2 off = rot * POISSON[i] * pen;
        lit += (uvz.z + dot(grad, off) - bias <= shadow_depth(m, uvz.xy + off))
            ? 1.0 : 0.0;
    }
    return lit / 32.0;
}

// Fraction of light reaching this fragment (0..1): 3x3 PCF over the
// packed-depth shadow map, each tap bilinearly weighted between the four
// texels around it — so the edge is a smooth ramp instead of the map's
// staircase (each texel is centimetres of ground, 30 cm on a 280 m plant).
// Outside the map = fully lit.
float map_light_at(sampler2D m, vec3 world) {
    vec4 lp = u_light_vp * vec4(world, 1.0);
    vec3 uvz = lp.xyz / lp.w * 0.5 + 0.5;
    // The derivatives before the early return: taken where only some of a
    // 2x2 quad goes on, they are undefined (some Intel and AMD drivers then
    // give garbage).
    vec3 ddx = dFdx(uvz);
    vec3 ddy = dFdy(uvz);
    if (uvz.x <= 0.0 || uvz.x >= 1.0 || uvz.y <= 0.0 || uvz.y >= 1.0
            || uvz.z >= 1.0) {
        return 1.0;
    }
    vec2 texel = 1.0 / vec2(textureSize(m, 0));
    // Receiver-plane depth correction (Isidoro): each PCF tap compares the
    // stored depth against the receiver PLANE evaluated AT the tap, not
    // against the centre fragment. The plane's depth gradient in MAP UV
    // space comes from the screen derivatives through the inverse Jacobian
    // — both components, so diagonal taps on a surface lying oblique to
    // the sun stay exact (a per-axis slope estimate under-covered them by
    // up to 2× and striped grazing faces with moiré acne). The clamp keeps
    // a degenerate 2×2 quad (silhouette pixels) from blowing the plane up.
    float det = ddx.x * ddy.y - ddx.y * ddy.x;
    vec2 grad = (abs(det) > 1e-12)
        ? vec2(ddy.y * ddx.z - ddx.y * ddy.z,
               ddx.x * ddy.z - ddy.x * ddx.z) / det
        : vec2(0.0);
    float glen = length(grad);
    if (glen > 8.0) {
        // Cap: a face seen edge-on by the sun has a near-infinite gradient;
        // uncapped it inflates the margin and paints a wide false-lit band
        // where such a face meets its roof. 8 covers every face that
        // actually SHOWS its lighting (the truly parallel ones are dark by
        // face shading anyway) while keeping the band under ~15 cm.
        grad *= 8.0 / glen;
        glen = 8.0;
    }
    // Margin: constant term + 1.5 texels of slope along the gradient
    // (covers the within-texel offset of both receiver and caster raster).
    float bias = u_shadow_bias + glen * texel.x * 1.5;
    if (u_shadow_soft > 0.0) {
        return soft_shadow_light(m, uvz, grad, bias, texel);
    }
    // The 4x4 texels under the kernel, each compared once against the
    // receiver plane at its own centre...
    vec2 size = vec2(textureSize(m, 0));
    vec2 st = uvz.xy * size - 0.5;
    vec2 cell = floor(st);
    vec2 f = st - cell;
    float t[16];
    for (int j = 0; j < 4; j++) {
        for (int i = 0; i < 4; i++) {
            vec2 uv = (cell + vec2(i - 1, j - 1) + 0.5) * texel;
            vec2 off = uv - uvz.xy;
            float d = shadow_depth(m, uv);
            t[j * 4 + i] = (uvz.z + dot(grad, off) - bias <= d) ? 1.0 : 0.0;
        }
    }
    // ...then the nine taps, each the bilinear blend of its 2x2.
    float lit = 0.0;
    for (int j = 0; j < 3; j++) {
        for (int i = 0; i < 3; i++) {
            float a = mix(t[j * 4 + i], t[j * 4 + i + 1], f.x);
            float b = mix(t[(j + 1) * 4 + i], t[(j + 1) * 4 + i + 1], f.x);
            lit += mix(a, b, f.y);
        }
    }
    return lit / 9.0;
}

// The light reaching this fragment: the model's map (camera-independent,
// kept across orbits) and the face-me figures' own map, drawn as the
// figures are drawn — facing the camera — so their shadow follows them.
float map_light(sampler2D m) {
    return map_light_at(m, v_world);
}

// The light at another point of the same surface (the shadow outline's
// neighbours); shadow_light() is this at the fragment.
float shadow_light_at(vec3 world) {
    if ((v_shadow_flags & 2) != 0 || u_instance_no_receive != 0) return 1.0;
    float lit = map_light_at(u_shadow_map, world);
    if (u_fig_shadow_enable == 1) {
        lit = min(lit, map_light_at(u_fig_shadow_map, world));
    }
    return lit;
}

float shadow_light() {
    return shadow_light_at(v_world);
}

// Hatching: parallel lines at 58 degrees, as a sketcher shades (after the
// hatching of the Croquis extension by Victor Crespo, GPL-3.0-or-later,
// github.com/vicc3d/croquis-ingetrazo, rewritten for the live view). Each
// line wavers a little along its length, its own way. Lines ``spacing``
// framebuffer pixels apart; returns the ink's coverage at this pixel, 0..1.
// A face's own shade is hatched this much sparser than a cast shadow.
const float OWN_SHADE_SPREAD = 1.6;
// ...and toned this much toward the shade darkness when drawn by hand.
const float OWN_SHADE_TONE = 0.35;

// Whether position ``t`` (framebuffer pixels along a line) falls on a dash
// of the shadow lines' line type (always, for a continuous one).
bool shadow_dash_on(float t) {
    if (u_shadow_dash_count < 2) return true;
    float period = 0.0;
    for (int i = 0; i < 8; i++) {
        if (i < u_shadow_dash_count) period += u_shadow_dash[i];
    }
    float r = mod(t, max(period, 0.001));
    for (int i = 0; i < 8; i++) {
        if (i >= u_shadow_dash_count) break;
        if (r < u_shadow_dash[i]) return i % 2 == 0;
        r -= u_shadow_dash[i];
    }
    return true;
}

// A number in [0, 1) for the pair (a, b): the hand-drawn hatching's dice.
float hand_dice(float a, float b) {
    return fract(sin(a * 12.9898 + b * 78.233) * 43758.5453);
}

// The gap the pen leaves before piece ``c`` of hatching line ``k``, in
// pixels: none a third of the time (the stroke runs on into the next
// piece), else a short lift.
float hand_gap(float k, float c, float cell) {
    if (hand_dice(k, c + 0.31) < 0.35) return 0.0;
    return (0.06 + 0.22 * hand_dice(k, c + 0.73)) * cell;
}

// Hand-drawn hatching (after the Croquis extension's hand strokes): every
// line has its own stroke length, waver, place, weight and ink; it runs in
// strokes that now and then join into a long one and elsewhere stop for a
// lift of the pen, thinner where they do. ``k`` is the line, ``along_px``
// the place along it and ``off_px`` the distance from its middle (pixels).
float hand_stroke(float k, float along_px, float off_px, float spacing) {
    float cell = mix(24.0, 70.0, hand_dice(k, 2.0)) * u_stroke_px;
    float shift = hand_dice(k, 1.0) * cell;
    float c = floor((along_px + shift) / cell);
    float at = along_px + shift - c * cell;                // 0..cell
    float g0 = hand_gap(k, c, cell);
    float g1 = hand_gap(k, c + 1.0, cell);
    float start = 0.5 * g0;
    float stop = cell - 0.5 * g1;
    if (at < start || at > stop) return 0.0;
    float u = (at - start) / max(stop - start, 1.0);
    float a = along_px / u_stroke_px;
    float waver = (0.10 * sin(a * mix(0.008, 0.02, hand_dice(k, 3.0)) + 6.2832 * hand_dice(k, 5.0))
                 + 0.04 * sin(a * mix(0.03, 0.06, hand_dice(k, 4.0)) + 6.2832 * hand_dice(k, 6.0)))
                 * spacing;
    float jog = (hand_dice(k, 7.0) - 0.5) * 0.3 * spacing;
    // A bow of its own per piece, nothing where two pieces join.
    float bow = (hand_dice(k, c + 0.59) - 0.5) * u_stroke_px * sin(3.14159 * u);
    float dist = abs(off_px - waver - jog - bow);
    float taper = 1.0;
    if (g0 > 0.0) taper = min(taper, 0.35 + 0.65 * clamp((at - start) / (0.25 * cell), 0.0, 1.0));
    if (g1 > 0.0) taper = min(taper, 0.35 + 0.65 * clamp((stop - at) / (0.25 * cell), 0.0, 1.0));
    float half_w = 0.5 * u_hatch_width_px * mix(0.7, 1.25, hand_dice(k, 8.0)) * taper;
    float ink = mix(0.55, 1.0, hand_dice(k, 9.0));
    return clamp(half_w + 0.5 - dist, 0.0, 1.0) * ink;
}

// Scribble: the pen goes to and fro fast while it creeps across, in bands
// ``band`` pixels deep; every stroke of the zigzag its own height and place
// in the band, so no row of peaks lines up. One layer of it.
float scribble_layer(float spacing, vec2 d, float phase, float salt) {
    vec2 n = vec2(-d.y, d.x);
    float band = 36.0 * u_stroke_px;
    float y = dot(gl_FragCoord.xy, d) + phase * band;
    float b = floor(y / band);
    float yl = y - b * band;                               // 0..band
    float w = 0.6 * spacing * mix(0.85, 1.2, hand_dice(b, 11.0 + salt));
    float x = dot(gl_FragCoord.xy, n) + hand_dice(b, 12.0 + salt) * 7.0 * w;
    float j0 = floor(x / w);
    float best = 1e9;
    for (int q = -1; q <= 1; q++) {
        float j = j0 + float(q);
        float h = band * mix(0.55, 1.0, hand_dice(j, b + salt * 7.0 + 0.3));
        float o = (band - h) * hand_dice(j, b + salt * 7.0 + 0.7);
        if (yl < o - 1.0 || yl > o + h + 1.0) continue;
        float ts = clamp((yl - o) / h, 0.0, 1.0);
        if (mod(j, 2.0) > 0.5) ts = 1.0 - ts;              // up, then down
        float dist = abs(x - (j + ts) * w) * h / sqrt(h * h + w * w);
        best = min(best, dist);
    }
    return clamp(0.5 * u_hatch_width_px + 0.5 - best, 0.0, 1.0)
         * mix(0.7, 1.0, hand_dice(b, 13.0 + salt));
}

// The scribble: two layers, the second turned a little and half a band
// off, crossing the first as a quick hand does over a dark shadow.
float scribble_cover(float spacing) {
    vec2 d = u_hatch_dir;
    const float turn = 0.16;
    vec2 d2 = vec2(d.x * cos(turn) - d.y * sin(turn), d.x * sin(turn) + d.y * cos(turn));
    return max(scribble_layer(spacing, d, 0.0, 0.0),
               0.85 * scribble_layer(spacing * 1.3, d2, 0.5, 1.0));
}

float hatch_cover(float spacing) {
    if (u_shadow_fill == 3) return scribble_cover(spacing);
    vec2 along_dir = u_hatch_dir;
    vec2 across_dir = vec2(-u_hatch_dir.y, u_hatch_dir.x);
    float along_px = dot(gl_FragCoord.xy, along_dir);
    float along = along_px / u_stroke_px;
    float across = dot(gl_FragCoord.xy, across_dir) / spacing;
    float k = floor(across + 0.5);
    float seed = fract(sin(k * 12.9898) * 43758.5453);
    float waver = 0.10 * sin(along * 0.021 + seed * 6.2832)
                + 0.04 * sin(along * 0.057 + seed * 17.0);
    float dist = abs(across - k - waver) * spacing;
    if (u_shadow_fill == 2) {
        // By hand: strokes instead of the line type's dashes.
        return hand_stroke(k, along_px, (across - k) * spacing, spacing);
    }
    // Each line's dashes start at their own place, as when drawn one by one.
    if (!shadow_dash_on(along_px + seed * 97.0)) return 0.0;
    return clamp(0.5 * u_hatch_width_px + 0.5 - dist, 0.0, 1.0) * 0.85;
}

// The shadow's edge: a band u_shadow_outline_px wide on the shadow's side,
// where a neighbour that far along the surface (left, right, above, below
// on the screen) is in the light. Measured on the light itself: the screen
// derivative of the shadow map's ramp rose and fell with its texels and
// cut the line into even pieces. Every lookup stays out of branches, so
// the derivatives inside them hold.
float outline_cover(float lit) {
    if (u_shadow_outline_px <= 0.0) return 0.0;
    vec3 ddx = dFdx(v_world) * u_shadow_outline_px;
    vec3 ddy = dFdy(v_world) * u_shadow_outline_px;
    float near_light = max(max(shadow_light_at(v_world + ddx), shadow_light_at(v_world - ddx)),
                           max(shadow_light_at(v_world + ddy), shadow_light_at(v_world - ddy)));
    float cover = smoothstep(0.35, 0.65, near_light) * (1.0 - smoothstep(0.35, 0.65, lit));
    // Dashed along the edge: its direction here is across the light's
    // gradient on the screen — taken out here, as ``cover`` changes from
    // pixel to pixel and a derivative inside its branch is undefined.
    vec2 g = vec2(dFdx(lit), dFdy(lit));
    if (cover > 0.0 && u_shadow_dash_count >= 2) {
        if (dot(g, g) > 1e-12) {
            vec2 tangent = normalize(vec2(-g.y, g.x));
            if (!shadow_dash_on(abs(dot(gl_FragCoord.xy, tangent)))) cover = 0.0;
        }
    }
    return cover;
}

// ``rgb`` in the shade: ``light`` of its own colour (1 = full light), the
// rest the shadow colour's, the same veil the ground's shadow is. With a
// black tint this is the plain product it always was.
vec3 in_shade(vec3 rgb, float light) {
    return rgb * light + u_shadow_tint * (1.0 - light);
}

// 4x4 Bayer matrix, thresholds strictly inside (0, 1) so alpha 0 always
// discards and alpha 1 always draws.
const float BAYER[16] = float[16](
     0.5/16.0,  8.5/16.0,  2.5/16.0, 10.5/16.0,
    12.5/16.0,  4.5/16.0, 14.5/16.0,  6.5/16.0,
     3.5/16.0, 11.5/16.0,  1.5/16.0,  9.5/16.0,
    15.5/16.0,  7.5/16.0, 13.5/16.0,  5.5/16.0);

float matte(vec3 n) {
    return 0.62 + 0.38 * abs(dot(n, u_light_fixed));
}

// The tone the bake gave a face of normal ``n`` (``Viewport._shade_factor``:
// the matte law in 1/32 steps; a degenerate normal its middle tone).
float baked_shade(vec3 n, float len_n) {
    if (len_n <= 1e-20) return 0.84375;
    return floor(matte(n / len_n) * 32.0 + 0.5) / 32.0;
}

float fog_amount() {
    float depth = u_fog_radial == 1 ? length(v_world - u_fog_eye)
                                    : dot(v_world - u_fog_eye, u_fog_forward);
    return smoothstep(u_fog_start, u_fog_end, depth);
}

void main() {
    if (u_screen_image == 1) {
        fragColor = texture(u_tex, v_uv);
        return;
    }
    // Taken before any discard, while the whole pixel quad is alive.
    vec3 n_local = cross(dFdx(v_local), dFdy(v_local));
    vec3 n_world = cross(dFdx(v_world), dFdy(v_world));
    if (u_stipple == 1) {
        if (mod(gl_FragCoord.x, 4.0) >= 1.0 && mod(gl_FragCoord.y, 4.0) >= 1.0)
            discard;
    } else if (u_stipple == 2) {
        if (mod(gl_FragCoord.x + gl_FragCoord.y, 6.0) >= 3.0) discard;
    } else if (u_stipple == 3) {
        if (mod(gl_FragCoord.x, 6.0) >= 2.0 || mod(gl_FragCoord.y, 6.0) >= 2.0)
            discard;
    } else if (u_stipple == 4) {
        vec2 o = (v_line_clip.xy / v_line_clip.w * 0.5 + 0.5) * u_viewport_px;
        if (mod(length(gl_FragCoord.xy - o), 2.0 * u_dash_px) >= u_dash_px)
            discard;
    }
    vec4 c;
    if (u_use_texture == 1) {
        vec4 texel = texture(u_tex, v_uv);
        if (u_material_opaque == 1) texel.a = 1.0;
        // Cutout transparency (face-me billboards, leaves, chain-link):
        // discard keeps the depth buffer honest behind the holes. Below the
        // 0.5 cut the test is DITHERED, not hard — mipmap minification
        // averages a sparse cutout's alpha toward its coverage fraction
        // (a chain-link fence reads ~0.12 at distance) and a hard cut would
        // erase it; the Bayer pattern keeps that fraction of pixels, drawn
        // opaque, so distant fences stay visible as a faint weave.
        // Translucent runs (u_opacity < 1) blend instead of cutting.
        if (u_opacity > 0.999 && texel.a < 0.5) {
            if (u_hard_cutout == 1) discard;
            int bx = int(mod(gl_FragCoord.x, 4.0));
            int by = int(mod(gl_FragCoord.y, 4.0));
            if (texel.a < BAYER[by * 4 + bx]) discard;
            c = vec4(texel.rgb * u_shade, 1.0);
        } else {
            c = vec4(texel.rgb * u_shade, texel.a * u_opacity);
        }
    } else {
        // Classic face culling colours: front = paper white, back =
        // blue-grey. Orientation is guaranteed outward by the engine, so a
        // visible back face means "you are looking at the inside" (or at a
        // genuinely inverted face).
        // u_use_vcolor: the batched face pass carries its per-face shaded
        // colour as a vertex attribute — ONE draw call for the whole model
        // instead of one per colour run. That pass draws imported REFERENCE
        // groups, whose faces show their own colour on both sides (the .skp format
        // paints each side; thin ironwork would otherwise flash the back
        // tint). The back tint stays on the user's own drawing (u_color
        // path), where it is honest "you are looking at the inside" feedback.
        vec4 front = (u_use_vcolor == 1) ? vec4(v_color, u_opacity) : u_color;
        c = (gl_FrontFacing || u_use_vcolor == 1) ? front : u_back_color;
        if (u_back_shade == 1 && !gl_FrontFacing && u_use_vcolor == 0
                && u_light_mode == 0) {
            float lb = length(n_world);
            if (lb > 1e-20) c.rgb *= matte(n_world / lb);
        }
    }
    if (u_light_mode != 0) {
        // The style's own light in place of the baked one (no branch on a
        // derivative: both normals were taken at the top of main).
        float baked = 1.0;
        if (u_use_texture == 1) {
            baked = u_shade;
        } else if (u_use_vcolor == 1 || u_color_baked == 1) {
            baked = baked_shade(n_local, length(n_local));
        }
        float light = 1.0;
        float lw = length(n_world);
        if (u_light_mode == 1 && lw > 1e-20) {
            light = CAMERA_AMBIENT + (1.0 - CAMERA_AMBIENT)
                * abs(dot(n_world / lw, u_view_dir));
        }
        c.rgb = min(c.rgb * (light / max(baked, 1e-3)), vec3(1.0));
    } else if (u_reshade == 1 && (u_use_texture == 1 || u_use_vcolor == 1)) {
        float ll = length(n_local);
        float lw = length(n_world);
        if (ll > 1e-20 && lw > 1e-20) {
            c.rgb = min(c.rgb * (matte(n_world / lw) / matte(n_local / ll)),
                        vec3(1.0));
        }
    }
    if (u_shadow_enable == 1) {
        if (u_shadow_overlay == 1) {
            // Ground catcher: the shadow and nothing else.
            float lit_g = shadow_light();
            float alpha = (1.0 - u_shadow_dark) * (1.0 - lit_g);
            vec3 ink = u_shadow_tint;
            if (u_shadow_fill >= 1) {
                // Hatched: the lines in the shadow, nothing between them.
                alpha = hatch_cover(u_hatch_px) * smoothstep(0.35, 0.65, 1.0 - lit_g);
                ink = u_shadow_ink;
            }
            float edge_g = outline_cover(lit_g);
            if (edge_g > 0.0) {
                ink = mix(ink, u_shadow_ink, edge_g / max(max(alpha, edge_g), 1e-4));
                alpha = max(alpha, edge_g);
            }
            if (u_fog_enable == 1) alpha *= 1.0 - fog_amount();
            fragColor = vec4(ink, alpha);
            return;
        }
        // Sun shading + cast shadows, composed the classic way: the sun
        // side of the model is bright, the far side sits at the flat shade
        // tone, and the map only speaks where the face actually SEES the
        // sun — a face turned away never samples it, which also kills every
        // residual bias artifact along its roof line.
        vec3 nrm = normalize(cross(dFdx(v_world), dFdy(v_world)));
        float ndl = dot(nrm, u_sun_dir);
        float lit = (ndl > 0.0) ? shadow_light() : 0.0;
        float sun = clamp(ndl * 1.5, 0.0, 1.0);
        // Unlit faces (#1273): the sun side keeps the paper's white, the
        // far side and the cast shadows take the shade.
        if (u_light_mode == 2) sun = (ndl > 0.0) ? 1.0 : 0.0;
        if (u_shadow_fill >= 1 && ndl > 0.0) {
            // Hatched: the face keeps its own light and the cast shadow is
            // drawn over it in lines. By hand, the face stays the paper's:
            // as in a sketch, the lines alone tell the shade.
            if (u_shadow_fill == 1) c.rgb = in_shade(c.rgb, mix(u_shadow_dark, 1.0, sun));
            // (By hand and in a scribble the face keeps the paper's colour.)
            c.rgb = mix(c.rgb, u_shadow_ink,
                        hatch_cover(u_hatch_px) * smoothstep(0.35, 0.65, 1.0 - lit));
        } else {
            if (u_shadow_fill < 2) c.rgb = in_shade(c.rgb, mix(u_shadow_dark, 1.0, sun * lit));
            // By hand or in a scribble, a face turned from the sun also gets
            // a soft tone, as a pencil laid flat: on a narrow face (a roof's
            // fascia, a slab's edge) the sparse lines alone left only bits,
            // and the edge beside it read as broken.
            else if (ndl <= 0.0) c.rgb = in_shade(c.rgb, mix(1.0, u_shadow_dark, OWN_SHADE_TONE));
            // A face turned from the sun (its own shade): its tone, and
            // sparser lines than a cast shadow's, as a sketcher tells the two.
            if (u_shadow_fill >= 1)
                c.rgb = mix(c.rgb, u_shadow_ink, hatch_cover(u_hatch_px * OWN_SHADE_SPREAD));
        }
        float edge = outline_cover(lit);
        if (ndl > 0.0) c.rgb = mix(c.rgb, u_shadow_ink, edge);
    }
    fragColor = vec4(mix(c.rgb, u_fade_color, u_fade), c.a * u_xray_opacity);
    if (u_fog_enable == 1) {
        fragColor.rgb = mix(fragColor.rgb, u_fog_color, fog_amount());
    }
}
