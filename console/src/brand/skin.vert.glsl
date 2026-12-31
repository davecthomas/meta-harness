#version 300 es
// The living skin (skin.ts): its sheet, drawn in the artwork's own units.
uniform vec4 frame;
in vec2 rest; in vec2 now; out vec2 p;
void main() {
  p = rest;
  vec2 q = (now - frame.xy) / frame.zw;
  gl_Position = vec4(q.x * 2.0 - 1.0, 1.0 - q.y * 2.0, 0.0, 1.0);
}
