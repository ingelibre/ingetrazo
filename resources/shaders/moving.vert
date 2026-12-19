#version 330 core
// An extension's moving objects (views/viewport/moving.py): the shape is
// uploaded once, each object gives its placement and its tint.
layout(location = 0) in vec3 a_pos;
layout(location = 1) in vec3 a_normal;
layout(location = 2) in vec2 a_uv;
layout(location = 3) in vec3 a_color;
layout(location = 4) in vec4 a_m0;
layout(location = 5) in vec4 a_m1;
layout(location = 6) in vec4 a_m2;
layout(location = 7) in vec4 a_m3;
layout(location = 8) in vec4 a_tint;
uniform mat4 u_mvp;
out vec3 v_world;
out vec3 v_normal;
out vec2 v_uv;
out vec4 v_color;

void main() {
    mat4 m = mat4(a_m0, a_m1, a_m2, a_m3);
    vec4 world = m * vec4(a_pos, 1.0);
    v_world = world.xyz;
    // The cofactors: right for uneven scales too, and never a division.
    mat3 r = mat3(m);
    v_normal = mat3(cross(r[1], r[2]), cross(r[2], r[0]), cross(r[0], r[1])) * a_normal;
    v_uv = a_uv;
    v_color = vec4(a_color, 1.0) * a_tint;
    gl_Position = u_mvp * world;
}
