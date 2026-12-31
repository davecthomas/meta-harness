// The living skin: a sheet laid exactly over a drawing's purple, bent as the drawing bends, so what is on it stays on
// the skin. Three things run through it, on skinClock.ts's times: a charge, from the crown to the arm tips; color
// cells that snap shut as it passes and open again in new colors; and photographs of real places, for those colors
// (photos/README.md), or a page of Muxxy's work that scrolls through it (pages/README.md). An octopus changes its look
// this way. The splash wears it all the time (alive.ts, Splash.tsx), and the header's logo for one round at each win
// (camo.ts).

import anemone from "./photos/anemone.jpg";
import coral from "./photos/coral.jpg";
import moss from "./photos/moss.jpg";
import sand from "./photos/sand.jpg";
import checks from "./pages/checks.svg";
import code from "./pages/code.svg";
import diff from "./pages/diff.svg";
import prd from "./pages/prd.svg";
import { cssPercent } from "../display";
import { flowOf } from "./flow";
import FRAGMENT from "./skin.frag.glsl?raw";
import VERTEX from "./skin.vert.glsl?raw";
import { isPage, kindOf, LOOKS, skinAt, type Pace } from "./skinClock";
import "./skin.css";

const PICTURES: Record<(typeof LOOKS)[number], string> = { "": "", coral, prd, code, diff, checks, moss, anemone, sand };

// The masks' longer side and the flow's, in pixels, and the halo's, which is blurred.
const MASK = 1024;
const FLOW = 284;
const HALO = 256;
// The sheet's squares, in the artwork's units.
const CELL = 10;
// How far the blur that gives a drawing its shape reaches, as a share of the mask's longer side.
const BLUR = 0.016;
// How far from the page's edge the skin stops, in pixels: the octopus swells a little as it breathes.
const EDGE = 8;
// The most pixels the skin is drawn with on a side: past this a sharper screen shows no more.
const MOST = 2048;

export interface Box {
  x: number;
  y: number;
  width: number;
  height: number;
}

// Points of a drawing at rest, and where they are now: x and y in turn, after move().
export interface Sheet {
  now: Float32Array;
  move: () => void;
}

export interface Wear {
  // The element the drawing fills. The skin's canvases go in it, over the drawing.
  host: HTMLElement;
  // The drawing at rest, as SVG text in the brand's colors, and how wide it is on the page, in pixels.
  art: string;
  width: number;
  // Where a charge enters it, in the drawing's units, or null for its left edge.
  enters: [number, number] | null;
  // How many units of the pattern one unit of the drawing is: a drawing shown small has a coarser one.
  grain: number;
  // How far across the drawing the name starts, in its units, when it holds the name: its letters have no line round
  // them, and need one while they show a page.
  name?: number;
  // How far a moving drawing reaches past its box, in its units.
  reach?: number;
  // The points of a drawing that bends. One that holds still needs none.
  sheet?: (xs: number[], ys: number[]) => Sheet;
  pace?: Pace;
}

export interface Worn {
  // Draws the skin as it is t seconds in, over the drawing as it is now.
  draw: (t: number) => void;
  // Takes the skin off.
  stop: () => void;
}

/** The viewBox of an SVG's text. */
export function boxOf(art: string): Box {
  const [x, y, width, height] = (/\bviewBox="([^"]+)"/.exec(art)?.[1] ?? "0 0 1 1").split(/[ ,]+/).map(Number);
  return { x, y, width, height };
}

// How far past its sides a drawing's skin may reach, in the drawing's units: as far as it asks, and never past the
// page's edge. On a phone the page would otherwise be wider than the screen, and scroll sideways.
export function sideReach(reach: number, units: number, host: { left: number; right: number; width: number }, page: number): number {
  const room = Math.min(host.left, page - host.right) - EDGE;
  return host.width ? Math.max(0, Math.min(reach, (room * units) / host.width)) : 0;
}

// The drawing with its purple in red and its cyan in green, so one picture of it holds both masks and what covers what.
export function asMask(art: string, width: number, height: number): string {
  return art
    .replace(/#670fdc/gi, "#ff0000")
    .replace(/#08e7f5/gi, "#00ff00")
    .replace(/#0a0a14/gi, "#000000")
    .replace("<svg ", `<svg width="${width}" height="${height}" `);
}

// Lets the browser draw a frame: getting the skin ready is a few pieces of work, done one at a time, so the octopus
// already moving on the page never stutters for it.
const aFrame = () => new Promise<void>((next) => setTimeout(next, 0));

/** Loads a picture, ready to draw. */
async function picture(source: string): Promise<HTMLImageElement> {
  const image = new Image();
  image.src = source;
  await image.decode();
  return image;
}

/** An image's pixels, drawn width by height. */
function pixels(image: HTMLImageElement, width: number, height: number): Uint8ClampedArray {
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const context = canvas.getContext("2d", { willReadFrequently: true });
  if (!context) throw new Error("this browser draws no pictures");
  context.drawImage(image, 0, 0, width, height);
  return context.getImageData(0, 0, width, height).data;
}

// One channel blurred: three passes of a running mean each way, which is close to a true soft blur.
function blurred(data: Uint8ClampedArray, width: number, height: number, by: number): Uint8Array {
  let from = Float32Array.from({ length: width * height }, (_, i) => data[i * 4]);
  for (let pass = 0; pass < 6; pass++) {
    const across = pass % 2 === 0;
    const [lines, length, next, line] = across ? [height, width, 1, width] : [width, height, width, 1];
    const to = new Float32Array(from.length);
    for (let l = 0; l < lines; l++) {
      let sum = 0;
      for (let i = -by; i < length; i++) {
        if (i + by < length) sum += from[l * line + (i + by) * next];
        if (i - by - 1 >= 0) sum -= from[l * line + (i - by - 1) * next];
        if (i >= 0) to[l * line + i * next] = sum / (2 * by + 1);
      }
    }
    from = to;
  }
  return Uint8Array.from(from);
}

/** The corners and triangles of the sheet: small squares wherever the drawing is. */
function squares(alpha: ArrayLike<number>, width: number, height: number, box: Box): { xs: number[]; ys: number[]; triangles: number[] } {
  const xs: number[] = [], ys: number[] = [], triangles: number[] = [];
  const across = Math.ceil(box.width / CELL), down = Math.ceil(box.height / CELL);
  const seen = new Map<number, number>();
  const corner = (i: number, j: number): number => {
    const key = j * (across + 1) + i;
    let found = seen.get(key);
    if (found === undefined) {
      found = xs.length;
      seen.set(key, found);
      xs.push(box.x + i * CELL);
      ys.push(box.y + j * CELL);
    }
    return found;
  };
  // A square is kept when the drawing is anywhere in it or in one beside it, so the drawing's edge is covered.
  const has = new Uint8Array((across + 2) * (down + 2));
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      if (alpha[y * width + x] < 8) continue;
      const i = Math.floor((x * box.width) / width / CELL), j = Math.floor((y * box.height) / height / CELL);
      for (let dj = 0; dj < 3; dj++) for (let di = 0; di < 3; di++) has[(j + dj) * (across + 2) + i + di] = 1;
    }
  }
  for (let j = 0; j < down; j++) {
    for (let i = 0; i < across; i++) {
      if (!has[(j + 1) * (across + 2) + i + 1]) continue;
      const a = corner(i, j), b = corner(i + 1, j), c = corner(i, j + 1), d = corner(i + 1, j + 1);
      triangles.push(a, b, c, b, d, c);
    }
  }
  return { xs, ys, triangles };
}

// The renderers that draw with the processor, on a computer with no graphics card. Each frame of the skin takes them so
// long that the page under it stops answering the keyboard.
const SOFTWARE = /swiftshader|llvmpipe|softpipe|software|basic render/i;

/** Whether a graphics card draws this context. A browser that does not say what draws it counts as one with a card. */
export function hasCard(gl: WebGL2RenderingContext): boolean {
  const named = gl.getExtension("WEBGL_debug_renderer_info");
  return !SOFTWARE.test(String(gl.getParameter(named ? named.UNMASKED_RENDERER_WEBGL : gl.RENDERER)));
}

/** Compiles the skin's two shaders into one program. */
function programOf(gl: WebGL2RenderingContext): WebGLProgram {
  const program = gl.createProgram();
  for (const [kind, text] of [[gl.VERTEX_SHADER, VERTEX], [gl.FRAGMENT_SHADER, FRAGMENT]] as const) {
    const shader = gl.createShader(kind);
    if (!shader) throw new Error("this browser gives the skin no shader");
    gl.shaderSource(shader, text);
    gl.compileShader(shader);
    gl.attachShader(program, shader);
  }
  gl.linkProgram(program);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(program) ?? "the skin's shaders do not link");
  return program;
}

// Puts the skin on a drawing. Null where the browser cannot draw it, or has no graphics card to draw it with: the
// drawing then stays the flat artwork, and none of the skin's pictures are loaded.
export async function wear({ host, art, width, enters, grain, name = Infinity, reach = 0, sheet, pace }: Wear): Promise<Worn | null> {
  if (typeof WebGL2RenderingContext === "undefined") return null;
  const canvas = document.createElement("canvas"), halo = document.createElement("canvas");
  const gl = canvas.getContext("webgl2", { premultipliedAlpha: true, antialias: true, failIfMajorPerformanceCaveat: true });
  const soft = halo.getContext("2d");
  if (!gl || !soft) return null;
  if (!hasCard(gl)) {
    gl.getExtension("WEBGL_lose_context")?.loseContext();
    return null;
  }

  const box = boxOf(art);
  const tall = (width * box.height) / box.width;
  const looks = await Promise.all([picture(`data:image/svg+xml,${encodeURIComponent(asMask(art, width, tall))}`), ...LOOKS.slice(1).map((name) => picture(PICTURES[name]))]);
  const [drawing, ...pictures] = looks;

  // The masks, and how a charge runs through the drawing.
  const size = (longest: number): [number, number] => {
    const scale = longest / Math.max(box.width, box.height);
    return [Math.round(box.width * scale), Math.round(box.height * scale)];
  };
  const [mw, mh] = size(MASK), [fw, fh] = size(FLOW);
  const mask = pixels(drawing, mw, mh);
  const alpha = Uint8Array.from({ length: mw * mh }, (_, i) => mask[i * 4 + 3]);
  await aFrame();
  const shape = blurred(mask, mw, mh, Math.max(1, Math.round((MASK * BLUR) / 2)));
  for (let i = 0; i < shape.length; i++) {
    mask[i * 4 + 2] = shape[i];
    mask[i * 4 + 3] = 255;
  }
  await aFrame();
  const small = pixels(drawing, fw, fh);
  const flow = flowOf(
    Uint8Array.from({ length: fw * fh }, (_, i) => small[i * 4 + 3]),
    fw,
    fh,
    enters && [((enters[0] - box.x) * fw) / box.width, ((enters[1] - box.y) * fh) / box.height],
  );

  await aFrame();
  const { xs, ys, triangles } = squares(alpha, mw, mh, box);
  const rest = new Float32Array(xs.length * 2);
  xs.forEach((x, i) => {
    rest[2 * i] = x;
    rest[2 * i + 1] = ys[i];
  });
  const moving = sheet?.(xs, ys) ?? { now: rest, move: () => undefined };
  await aFrame();

  // The canvases cover the drawing's box and what it may reach past it, worked out again when the window changes.
  const frame: Box = { x: box.x, y: box.y - reach, width: box.width, height: box.height + 2 * reach };
  let fitted = false;
  const refit = () => (fitted = false);
  const fit = () => {
    fitted = true;
    const side = sideReach(reach, box.width, host.getBoundingClientRect(), document.documentElement.clientWidth);
    frame.x = box.x - side;
    frame.width = box.width + 2 * side;
    for (const layer of [halo, canvas]) {
      Object.assign(layer.style, {
        position: "absolute",
        left: cssPercent((-100 * side) / box.width),
        top: cssPercent((-100 * reach) / box.height),
        width: cssPercent((100 * frame.width) / box.width),
        height: cssPercent((100 * frame.height) / box.height),
        pointerEvents: "none",
      });
    }
    halo.width = HALO;
    halo.height = Math.round((HALO * frame.height) / frame.width);
    // The next draw sizes the skin's own pixels again.
    canvas.width = 1;
  };
  for (const layer of [halo, canvas]) layer.setAttribute("aria-hidden", "true");
  canvas.className = "living-skin";
  halo.className = "living-halo";
  fit();

  const program = programOf(gl);
  gl.useProgram(program);
  const points = (name: string, data: Float32Array, use: number): WebGLBuffer => {
    const buffer = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
    gl.bufferData(gl.ARRAY_BUFFER, data, use);
    const place = gl.getAttribLocation(program, name);
    gl.enableVertexAttribArray(place);
    gl.vertexAttribPointer(place, 2, gl.FLOAT, false, 0, 0);
    return buffer;
  };
  points("rest", rest, gl.STATIC_DRAW);
  const now = points("now", moving.now, gl.DYNAMIC_DRAW);
  gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, gl.createBuffer());
  gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, new Uint32Array(triangles), gl.STATIC_DRAW);

  const texture = (unit: number, wrap: number, smaller: number, fill: () => void): WebGLTexture => {
    const made = gl.createTexture();
    gl.activeTexture(gl.TEXTURE0 + unit);
    gl.bindTexture(gl.TEXTURE_2D, made);
    fill();
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, wrap);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, wrap);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, smaller);
    if (smaller !== gl.LINEAR) gl.generateMipmap(gl.TEXTURE_2D);
    return made;
  };
  texture(0, gl.CLAMP_TO_EDGE, gl.LINEAR_MIPMAP_LINEAR, () => gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, mw, mh, 0, gl.RGBA, gl.UNSIGNED_BYTE, new Uint8Array(mask.buffer)));
  texture(1, gl.CLAMP_TO_EDGE, gl.LINEAR, () => gl.texImage2D(gl.TEXTURE_2D, 0, gl.R16F, fw, fh, 0, gl.RED, gl.FLOAT, flow));
  // A page goes on from its end to its start, and a mirrored one could not be read.
  const worn = pictures.map((shown, i) => texture(2, isPage(i + 1) ? gl.REPEAT : gl.MIRRORED_REPEAT, gl.LINEAR_MIPMAP_LINEAR, () => gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, shown)));

  const at = (name: string) => gl.getUniformLocation(program, name);
  ["mask", "flow", "was", "next"].forEach((name, unit) => gl.uniform1i(at(name), unit));
  gl.uniform4f(at("view"), box.x, box.y, box.width, box.height);
  gl.uniform1f(at("grain"), grain);
  gl.uniform1f(at("name"), Math.min(name, box.x + 2 * box.width));
  const [framed, charges, wears, pages, scroll, front, time, glow] = ["frame", "charges", "wears", "pages", "scroll", "front", "time", "glow"].map(at);
  gl.enable(gl.BLEND);
  gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
  gl.clearColor(0, 0, 0, 0);

  const off = () => {
    canvas.remove();
    halo.remove();
  };
  // A browser short of memory may take the drawing's context back: the flat artwork is under it.
  canvas.addEventListener("webglcontextlost", off);
  host.append(halo, canvas);
  window.addEventListener("resize", refit);

  const draw = (t: number): void => {
    if (gl.isContextLost()) return;
    if (!fitted) fit();
    const across = Math.min(MOST, Math.round(canvas.offsetWidth * (window.devicePixelRatio || 1)));
    if (!across) return;
    if (canvas.width !== across) {
      canvas.width = across;
      canvas.height = Math.round((across * frame.height) / frame.width);
    }
    gl.viewport(0, 0, canvas.width, canvas.height);
    const skin = skinAt(t, pace);
    moving.move();
    gl.bindBuffer(gl.ARRAY_BUFFER, now);
    gl.bufferSubData(gl.ARRAY_BUFFER, 0, moving.now);
    [skin.was, skin.next].forEach((look, i) => {
      gl.activeTexture(gl.TEXTURE2 + i);
      gl.bindTexture(gl.TEXTURE_2D, worn[Math.max(0, look - 1)]);
    });
    gl.uniform4f(framed, frame.x, frame.y, frame.width, frame.height);
    gl.uniform4f(charges, ...skin.charge, ...skin.second);
    gl.uniform2f(wears, skin.was ? 1 : 0, skin.next ? 1 : 0);
    gl.uniform2f(pages, kindOf(skin.was), kindOf(skin.next));
    gl.uniform2f(scroll, ...skin.scroll);
    gl.uniform1f(front, skin.front);
    gl.uniform1f(time, t);
    const pass = (light: number): void => {
      gl.uniform1f(glow, light);
      gl.clear(gl.COLOR_BUFFER_BIT);
      gl.drawElements(gl.TRIANGLES, triangles.length, gl.UNSIGNED_INT, 0);
    };
    // The light on its own first, small, for the glow round the drawing (skin.css blurs it). Then the skin.
    soft.clearRect(0, 0, halo.width, halo.height);
    if (skin.charge[1] + skin.second[1] > 0) {
      pass(1);
      soft.drawImage(canvas, 0, 0, halo.width, halo.height);
    }
    pass(0);
  };
  const stop = (): void => {
    canvas.removeEventListener("webglcontextlost", off);
    window.removeEventListener("resize", refit);
    off();
    // Browsers hold a few contexts at once: this gives its own back now, and not when it is collected.
    gl.getExtension("WEBGL_lose_context")?.loseContext();
  };
  return { draw, stop };
}
