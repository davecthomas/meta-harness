#version 300 es
// mask: red is the purple that shows, green the cyan line round it, blue the purple blurred, for its shape.
// flow: how far each place is from where the charge enters. charges: how far each has run and how strong it is.
// wears: whether it wears a picture ahead of the change and behind it, and pages: whether that is a page (skinClock.ts
// kindOf), which has scrolled this far. glow: only the light, for the halo. name: how far across the drawing the name starts.
precision highp float;
in vec2 p; out vec4 color;
uniform sampler2D mask, flow, was, next;
uniform vec4 view, charges; uniform vec2 wears, pages, scroll; uniform float front, time, glow, grain, name;

float hash(vec2 q) { return fract(sin(dot(q, vec2(127.1, 311.7))) * 43758.5453); }
vec2 hash2(vec2 q) { return vec2(hash(q), hash(q + 19.7)); }
float noise(vec2 q) {
  vec2 i = floor(q), f = fract(q);
  f = f * f * (3.0 - 2.0 * f);
  return mix(mix(hash(i), hash(i + vec2(1, 0)), f.x), mix(hash(i + vec2(0, 1)), hash(i + vec2(1, 1)), f.x), f.y);
}
vec2 onArt(vec2 q) { return (q - view.xy) / view.zw; }
float along(vec2 q) { return texture(flow, onArt(q)).r; }

// How brightly the charges light a place: a sharp front with a tail behind it.
float lit(float at, float ragged) {
  float sum = 0.0;
  for (int i = 0; i < 2; i++) {
    vec2 one = i == 0 ? charges.xy : charges.zw;
    float behind = mix(-0.05, 1.3, one.x) - at - ragged;
    sum += one.y * pow(clamp(1.0 - behind / 0.26, 0.0, 1.0), 2.0) * smoothstep(-0.012, 0.006, behind);
  }
  return sum;
}

// One layer of color cells. x: how much a cell covers here. y: 1 where the change has passed it. zw: its middle.
// shut: how far the change has snapped it shut. Everything is worked out at a cell's middle, so it acts as one.
vec4 cells(float size, float seed, out float shut) {
  vec2 q = p * grain / size + seed, i = floor(q), middle = vec2(0.0);
  float d = 9.0;
  for (int y = -1; y <= 1; y++) for (int x = -1; x <= 1; x++) {
    vec2 c = i + vec2(x, y), m = c + 0.12 + 0.76 * hash2(c);
    float e = distance(q, m);
    if (e < d) { d = e; middle = m; }
  }
  vec2 c = (middle - seed) * size;
  float passed = mix(-0.14, 1.2, front) - along(c / grain) - (hash(middle * 3.7) - 0.5) * 0.085 - (noise(c / 120.0 + 3.0) - 0.5) * 0.10;
  shut = smoothstep(-0.055, 0.0, passed) * (1.0 - smoothstep(0.03, 0.17, passed)) * step(0.001, front) * step(front, 0.999);
  float open = (1.0 - shut) * 0.80 + 0.07;
  return vec4(1.0 - smoothstep(open - 0.10, open + 0.10, d), step(0.008, passed) * step(0.001, front), c);
}
vec3 photo(float after, vec2 q) {
  vec2 at = q / 900.0 + vec2(-0.40, 0.0);
  return after > 0.5 ? texture(next, at).rgb : texture(was, at).rgb;
}
// A page of Muxxy's work, one page over the whole drawing, from its left edge. across and down: how far apart two pixels are
// on it. One whose lines are done in turn is two pages wide, with every line done on the second. A line, LINE tall,
// moves over to it as the page scrolls: DONE units of lines for each unit scrolled, from WAIT units on.
const float PAGE = 1520.0, LINE = 52.0, DONE = 6.0, WAIT = 300.0;
vec3 page(float after, vec2 q, vec2 across, vec2 down) {
  ivec2 size = after > 0.5 ? textureSize(next, 0) : textureSize(was, 0);
  float gone = after > 0.5 ? scroll.y : scroll.x, wide = after > 0.5 ? pages.y : pages.x;
  vec2 units = vec2(PAGE, PAGE * float(size.y) / float(size.x)) * wide, at = q - view.xy * grain + vec2(0.0, gone);
  if (wide > 1.5 && floor(at.y / LINE) * LINE < gone * DONE - WAIT) at.x += PAGE;
  at /= units;
  return after > 0.5 ? textureGrad(next, at, across / units, down / units).rgb : textureGrad(was, at, across / units, down / units).rgb;
}
bool isPage(float after) { return (after > 0.5 ? pages.y : pages.x) > 0.5; }
// What a color cell shows of what is worn: its color at the cell's middle. A page's is a blur of a few letters.
vec3 worn(float after, vec2 middle) {
  return isPage(after) ? page(after, middle, vec2(26.0, 0.0), vec2(0.0, 26.0)) * 1.25 : photo(after, middle);
}

void main() {
  vec2 q = p * grain;
  vec4 m = texture(mask, onArt(p));
  float at = along(p), sway = noise(q / 150.0 + time * 0.6) - 0.5;
  // The charge: threads of light in the tail behind each front, cyan at the ends and violet between.
  float l = lit(at, sway * 0.10);
  vec2 bent = q / 95.0 + 1.1 * vec2(noise(q / 60.0 + time * 1.7), noise(q / 60.0 + 40.0 - time * 1.5));
  float thick = 1.0 - smoothstep(0.0, 0.075, abs(noise(bent * 1.25 + time * 0.7) - 0.5));
  float thin = 1.0 - smoothstep(0.0, 0.07, abs(noise(bent * 2.9 - time * 1.3) - 0.5));
  float hot = l * (2.1 * thick + 1.2 * thin + 0.30) + 0.9 * pow(l, 4.0);
  float violet = smoothstep(0.18, 0.45, at + sway * 0.15) * (1.0 - smoothstep(0.70, 0.95, at + sway * 0.15));
  vec3 tint = mix(vec3(0.05, 0.80, 1.0), vec3(0.80, 0.34, 1.0), violet);
  vec3 light = (tint * hot * 1.35 + vec3(0.9) * smoothstep(0.9, 2.1, hot)) * m.r + vec3(0.55, 1.0, 1.0) * l * 1.1 * m.g;
  if (glow > 0.5) { color = vec4(light, 0.0); return; }

  float shutBig, shutSmall;
  vec4 big = cells(27.0, 3.0, shutBig), small = cells(13.0, 11.0, shutSmall);
  float wear = big.y > 0.5 ? wears.y : wears.x, wearSmall = small.y > 0.5 ? wears.y : wears.x;
  float busy = max(shutBig, shutSmall), any = max(wear, wearSmall);
  // The artwork is flat, so a photograph is shaded by how near the drawing's edge each place is.
  vec2 step1 = 9.0 / grain / view.zw, u = onArt(p);
  vec2 slope = 2.6 * vec2(
    texture(mask, u + vec2(step1.x, 0.0)).b - texture(mask, u - vec2(step1.x, 0.0)).b,
    texture(mask, u + vec2(0.0, step1.y)).b - texture(mask, u - vec2(0.0, step1.y)).b);
  float shade = 0.52 + 0.56 * smoothstep(0.42, 0.98, m.b) + clamp(dot(slope, vec2(0.45, 0.9)), -0.30, 0.34);
  vec3 purple = vec3(0.404, 0.059, 0.863);
  // Mid-change: pale skin under two layers of cells, each in its new color once the change has passed it.
  vec3 c = mix(vec3(0.80, 0.70, 1.0), vec3(0.72, 0.95, 1.0), busy);
  c = mix(c, mix(purple, worn(small.y, small.zw), wearSmall), small.x);
  c = mix(c, mix(purple, worn(big.y, big.zw), wear), big.x * (0.55 + 0.45 * busy));
  // Settled: the photograph itself, with only a trace of the cells in it, or the page, flat and in its own colors.
  bool reads = isPage(big.y);
  vec3 calm = mix(purple, reads ? page(big.y, q, dFdx(q), dFdy(q)) : photo(big.y, q) * 1.12 * mix(0.90, 1.05, big.x), wear);
  c = mix(calm, c, smoothstep(0.02, 0.5, busy)) * mix(1.0, shade, reads ? 0.0 : any * (1.0 - 0.6 * busy));
  // A page is black or white, and the name has no cyan line round it as the octopus does: it is given one, or a console
  // page of the same color would swallow it.
  // White paper on a white console page needs more: a heavier line, and a shadow inside it.
  if (reads) {
    float paper = smoothstep(0.6, 0.9, page(big.y, q, vec2(300.0, 0.0), vec2(0.0, 300.0)).g), own = step(name, p.x) * wear * (1.0 - busy);
    c *= mix(vec3(1.0), vec3(0.60, 0.72, 0.86), own * paper * (1.0 - smoothstep(0.62, 0.98, m.b)));
    c = mix(c, vec3(0.03, 0.91, 0.96) * mix(1.0, 0.86, paper), own * (1.0 - smoothstep(0.56 + 0.08 * paper, 0.64 + 0.10 * paper, m.b)));
  }
  // Where it is only its own purple, the artwork under the sheet shows.
  float cover = m.r * max(any, smoothstep(0.02, 0.3, busy));
  color = vec4(c * cover + light, cover);
}
