#version 330 core
// See moving.vert. Lit by the faces' own law (basic.frag, matte()): a floor
// plus the rest by the angle to the light, on both sides of a face.
in vec3 v_world;
in vec3 v_normal;
in vec2 v_uv;
in vec4 v_color;
uniform sampler2D u_tex;
uniform int u_use_texture;
uniform int u_lit;
uniform vec3 u_light;
uniform float u_floor;
uniform int u_fog_enable;
uniform int u_fog_radial;
uniform vec3 u_fog_eye;
uniform vec3 u_fog_forward;
uniform vec3 u_fog_color;
uniform float u_fog_start;
uniform float u_fog_end;
out vec4 fragColor;

void main() {
    vec4 c = v_color;
    if (u_use_texture == 1) c *= texture(u_tex, v_uv);
    if (c.a < 0.02) discard;
    float len = length(v_normal);
    if (u_lit == 1 && len > 1e-12)
        c.rgb *= u_floor + (1.0 - u_floor) * abs(dot(v_normal / len, u_light));
    if (u_fog_enable == 1) {
        float depth = u_fog_radial == 1 ? length(v_world - u_fog_eye)
                                        : dot(v_world - u_fog_eye, u_fog_forward);
        c.rgb = mix(c.rgb, u_fog_color, smoothstep(u_fog_start, u_fog_end, depth));
    }
    fragColor = c;
}
