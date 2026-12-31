import { decimal } from "../display";
import type { Sheet } from "./skin";

// The octopus, alive. Every point of every path of the symbol is moved by one field of motion that follows
// each arm's centerline, so the three color layers stay in register and nothing is cut apart. An arm bends
// along its length: a wave of curl travels from where it joins the body out to its tip.

// Each arm's centerline in the symbol's own units (1418 square), from the body out to the tip, down its middle.
type Point = [number, number];
const LEFT: Point[][] = [
  [[643, 770], [567, 775], [482, 766], [364, 752], [288, 704], [261, 633], [299, 560], [369, 528], [427, 539], [460, 574]],
  [[643, 834], [567, 874], [482, 900], [383, 882], [284, 855], [213, 877], [176, 941], [199, 1005], [250, 1044]],
  [[638, 908], [562, 971], [501, 1002], [435, 1016], [359, 1051], [314, 1120], [331, 1182], [380, 1214], [429, 1223]],
  [[688, 908], [629, 1002], [567, 1082], [545, 1153], [579, 1218], [648, 1248], [707, 1208]],
];
const CENTER = 730;
export const SPINES: Point[][] = [...LEFT, ...LEFT.map((line) => line.map(([x, y]): Point => [2 * CENTER - x, y]))];

const SAMPLES = 48;
// How far from its centerline an arm's own edge is: as wide as it starts to past its middle, then down to a point. And
// how soon the pull fades past that.
const HALF_WIDTH = 86;
const TIP_WIDTH = 13;
const halfWidth = (u: number): number => TIP_WIDTH + (HALF_WIDTH - TIP_WIDTH) * (1 - Math.max(0, (u - 0.5) / 0.5) ** 1.6);
const FADE = 26;

// A centerline resampled to even steps, with each step's direction.
interface Arm {
  pts: Point[];
  step: number[];
  angle: number[];
  length: number;
}

function resample(line: Point[]): Arm {
  const lengths = [0];
  for (let i = 1; i < line.length; i++) lengths.push(lengths[i - 1] + Math.hypot(line[i][0] - line[i - 1][0], line[i][1] - line[i - 1][1]));
  const total = lengths[lengths.length - 1];
  // A smooth curve through the points (Catmull-Rom), so the arm has no corners to bend at.
  const at = (u: number): Point => {
    const d = u * total;
    let k = 1;
    while (k < line.length - 1 && lengths[k] < d) k++;
    const t = (d - lengths[k - 1]) / (lengths[k] - lengths[k - 1] || 1);
    const p0 = line[Math.max(0, k - 2)], p1 = line[k - 1], p2 = line[k], p3 = line[Math.min(line.length - 1, k + 1)];
    const c = (a: number, b: number, c2: number, d2: number) => 0.5 * (2 * b + (-a + c2) * t + (2 * a - 5 * b + 4 * c2 - d2) * t * t + (-a + 3 * b - 3 * c2 + d2) * t * t * t);
    return [c(p0[0], p1[0], p2[0], p3[0]), c(p0[1], p1[1], p2[1], p3[1])];
  };
  const pts: Point[] = [];
  for (let i = 0; i <= SAMPLES; i++) pts.push(at(i / SAMPLES));
  const step: number[] = [], angle: number[] = [];
  let length = 0;
  for (let i = 0; i < SAMPLES; i++) {
    const dx = pts[i + 1][0] - pts[i][0], dy = pts[i + 1][1] - pts[i][1];
    step.push(Math.hypot(dx, dy));
    angle.push(Math.atan2(dy, dx));
    length += step[i];
  }
  return { pts, step, angle, length };
}

// The symbol's paths as points. Its path data is absolute M, C and Z only, each path moved by a translate.
interface Shape extends Points {
  path: SVGPathElement;
  ops: [string, number][];
}
// Points of the artwork, and how each follows the arms once bound to them (bind).
interface Points {
  xs: Float32Array;
  ys: Float32Array;
  arm: Int8Array;
  at: Float32Array;
  share: Float32Array;
  ox: Float32Array;
  oy: Float32Array;
  pull: Float32Array;
}

function unbound(xs: Float32Array, ys: Float32Array): Points {
  const none = new Float32Array(0);
  return { xs, ys, arm: new Int8Array(0), at: none, share: none, ox: none, oy: none, pull: none };
}

function parse(svg: SVGSVGElement): Shape[] {
  const shapes: Shape[] = [];
  for (const path of Array.from(svg.querySelectorAll("path"))) {
    const move = /translate\(([-\d.]+)[ ,]+([-\d.]+)\)/.exec(path.getAttribute("transform") || "");
    const dx = move ? Number(move[1]) : 0, dy = move ? Number(move[2]) : 0;
    const tokens = (path.getAttribute("d") ?? "").match(/[MCZ]|-?\d*\.?\d+(?:e-?\d+)?/gi) ?? [];
    const ops: [string, number][] = [], xs: number[] = [], ys: number[] = [];
    let op = "";
    for (let i = 0; i < tokens.length; ) {
      if (/[MCZ]/i.test(tokens[i])) {
        op = tokens[i++].toUpperCase();
        if (op === "Z") ops.push(["Z", 0]);
        continue;
      }
      const count = op === "C" ? 3 : 1;
      ops.push([op, count]);
      for (let n = 0; n < count; n++) {
        xs.push(Number(tokens[i++]) + dx);
        ys.push(Number(tokens[i++]) + dy);
      }
      if (op === "M") op = "L";
    }
    path.removeAttribute("transform");
    shapes.push({ path, ops, ...unbound(Float32Array.from(xs), Float32Array.from(ys)) });
  }
  return shapes;
}

const smooth = (a: number, b: number, x: number): number => {
  const t = Math.min(1, Math.max(0, (x - a) / (b - a)));
  return t * t * (3 - 2 * t);
};

// The head and body, which hold still: the arms' motion fades to nothing toward it, so a curling tip that
// passes close to the head does not drag the head's outline along.
const BODY: Point[] = [
  [731, 88], [880, 112], [985, 195], [1031, 345], [1005, 450], [978, 550], [922, 632], [905, 720], [862, 800], [800, 900], [731, 965],
  [662, 900], [600, 800], [557, 720], [540, 632], [484, 550], [457, 450], [431, 345], [477, 195], [582, 112],
];

// The round head is soft: it swells and sinks as an octopus's mantle does when it breathes, and leans a moment behind
// the arms. Only what sits above the brow moves, more toward the crown, so the eyes and the neck hold still.
const NECK_Y = 500;
const CROWN_Y = 330;
export function mantle(x: number, y: number, t: number, energy: number): [number, number] {
  if (y >= NECK_Y) return [0, 0];
  const up = (NECK_Y - y) / (NECK_Y - 88);
  const w = smooth(0, 1, (NECK_Y - y) / (NECK_Y - CROWN_Y));
  const swell = (0.02 + 0.035 * energy) * Math.sin(t * (2.1 + 3.4 * energy));
  const lean = (5 + 26 * energy) * Math.sin(t * (1.05 + 2.3 * energy) - 0.7) * Math.pow(up, 1.6);
  return [(x - 731) * w * swell + lean, (y - NECK_Y) * w * -0.8 * swell];
}
// How far outside the body that motion is whole again: a wide band at an arm's base, and a narrow one past its middle,
// where an upper arm's tip curls to within a hair of the head and must still leave it.
const BASE_FADE: Point = [0, 80];
const TIP_FADE: Point = [9, 22];

// How far a point is outside the body's outline; 0 inside it.
function outsideBody(x: number, y: number): number {
  let inside = false, nearest = Infinity;
  for (let i = 0, j = BODY.length - 1; i < BODY.length; j = i++) {
    const [x1, y1] = BODY[i], [x2, y2] = BODY[j];
    if (y1 > y !== y2 > y && x < ((x2 - x1) * (y - y1)) / (y2 - y1) + x1) inside = !inside;
    const dx = x2 - x1, dy = y2 - y1;
    const t = Math.min(1, Math.max(0, ((x - x1) * dx + (y - y1) * dy) / (dx * dx + dy * dy)));
    nearest = Math.min(nearest, Math.hypot(x - x1 - t * dx, y - y1 - t * dy));
  }
  return inside ? 0 : nearest;
}

// For each point: the two arms nearest it, where along each, how much of each it follows, and its place
// relative to each arm there. A point in the gap between two arms follows both in part, so an outline that
// runs from one arm to the next bends smoothly and never tears.
const NEAR = 2;
const SHARP = 6;
function bind(shapes: Points[], arms: Arm[]): void {
  for (const shape of shapes) {
    const n = shape.xs.length;
    shape.arm = new Int8Array(n * NEAR).fill(-1);
    shape.at = new Float32Array(n * NEAR);
    shape.share = new Float32Array(n * NEAR);
    shape.ox = new Float32Array(n * NEAR);
    shape.oy = new Float32Array(n * NEAR);
    shape.pull = new Float32Array(n);
    for (let p = 0; p < n; p++) {
      const x = shape.xs[p], y = shape.ys[p];
      const found: { a: number; at: number; score: number; pull: number; share: number }[] = [];
      for (let a = 0; a < arms.length; a++) {
        const { pts } = arms[a];
        let best = Infinity, at = 0, dist = 0;
        for (let i = 0; i <= SAMPLES; i++) {
          const d = Math.hypot(x - pts[i][0], y - pts[i][1]);
          // Judged against the arm's own width there, so a thin tip does not claim what is near it.
          const reach = halfWidth(i / SAMPLES);
          if (d / reach < best) {
            best = d / reach;
            at = i;
            dist = d;
          }
        }
        const reach = halfWidth(at / SAMPLES);
        found.push({ a, at, score: best, pull: 1 - smooth(reach, reach + FADE, dist), share: 0 });
      }
      found.sort((one, other) => one.score - other.score);
      let total = 0;
      for (let k = 0; k < NEAR; k++) {
        const f = found[k];
        f.share = Math.exp(-SHARP * f.score * f.score) * f.pull;
        total += f.share;
      }
      const out = smooth(0.2, 0.5, found[0].at / SAMPLES), fade = (k: 0 | 1) => BASE_FADE[k] + (TIP_FADE[k] - BASE_FADE[k]) * out;
      shape.pull[p] = Math.max(found[0].pull, found[1].pull * (found[1].share / (total || 1))) * smooth(fade(0), fade(1), outsideBody(x, y));
      for (let k = 0; k < NEAR; k++) {
        const f = found[k], pts = arms[f.a].pts;
        shape.arm[p * NEAR + k] = f.a;
        shape.at[p * NEAR + k] = f.at;
        shape.share[p * NEAR + k] = total ? f.share / total : k === 0 ? 1 : 0;
        shape.ox[p * NEAR + k] = x - pts[f.at][0];
        shape.oy[p * NEAR + k] = y - pts[f.at][1];
      }
    }
  }
}

// How far each arm's direction turns at each step along it, at time t (seconds). energy: 1 while it flails,
// falling to 0 for the slow sway.
function turns(index: number, t: number, energy: number, out: Float32Array): void {
  const seed = index * 2.399963; // each arm out of step with the others
  const side = index < 4 ? 1 : -1;
  // The two upper arms curl back toward the head, so they move less than the rest.
  const upper = index % 4 === 0 ? 0.6 : 1;
  const wide = (0.07 + 0.47 * energy) * upper;
  const quick = 0.9 + 5.2 * energy;
  for (let i = 0; i < SAMPLES; i++) {
    const u = i / SAMPLES;
    // Nothing at the body, more toward the tip: the tip trails the base.
    const grow = Math.pow(u, 1.25);
    const wave =
      Math.sin(quick * t - 4.4 * u + seed) +
      0.42 * Math.sin(quick * 1.73 * t - 7.1 * u + seed * 1.7) +
      0.25 * Math.sin(quick * 0.41 * t + seed * 0.6);
    out[i] = side * wide * grow * wave;
  }
}

// A grab: the nearest arm reaches out for a point, touches it and draws back. It is one movement out and one back: the
// bend that puts the arm's tip on the point is worked out once, and the arm goes from its sway to that bend and home
// again, with no sway of its own while it is out. Seconds to reach out, to touch and to draw back.
export const GRAB_OUT = 0.45;
export const GRAB_TOUCH = 0.12;
export const GRAB_BACK = 0.75;
// How far out the arm is, 0 to 1, a number of seconds after the click. It starts and stops gently, and never goes past.
export function grabAt(seconds: number): number {
  const ease = (u: number) => u * u * u * (10 - 15 * u + 6 * u * u);
  if (seconds <= 0 || seconds >= GRAB_OUT + GRAB_TOUCH + GRAB_BACK) return 0;
  if (seconds < GRAB_OUT) return ease(seconds / GRAB_OUT);
  return 1 - ease(Math.max(0, seconds - GRAB_OUT - GRAB_TOUCH) / GRAB_BACK);
}
const near0 = (angle: number): number => Math.atan2(Math.sin(angle), Math.cos(angle));

// How much of its curl an arm loses as it reaches, the sharpest it may bend from one step to the next (its
// own curl may be sharper), and how many
// rounds it takes to work the bend out, each moving the tip at most so far.
const UNCURL = 0.75;
const BEND_MOST = 0.14;
const ROUNDS = 60;
const ROUND_MOST = 70;
// How far each step along an arm turns for its tip to reach a point, or to come as near as it can. The arm uncurls, and
// the rest of the bend is spread along it, so it reaches as one curve.
function reachFor(arm: Arm, x: number, y: number): Float32Array {
  const [bx, by] = arm.pts[0];
  // The base hardly bends, so the skin it shares with the next arm does not tear.
  const gives = Array.from({ length: SAMPLES }, (_, i) => smooth(0.04, 0.4, i / SAMPLES));
  const rests = arm.angle.map((angle, i) => (i ? near0(angle - arm.angle[i - 1]) : 0));
  const bend = rests.map((rest, i) => -UNCURL * rest * gives[i]);
  const xs = new Float64Array(SAMPLES + 1).fill(bx), ys = new Float64Array(SAMPLES + 1).fill(by);
  const turn = new Float32Array(SAMPLES);
  const far = Math.hypot(x - bx, y - by), most = arm.length * 0.97;
  const tx = bx + (x - bx) * Math.min(1, most / (far || 1)), ty = by + (y - by) * Math.min(1, most / (far || 1));
  for (let round = 0; round <= ROUNDS; round++) {
    let sum = 0;
    for (let i = 0; i < SAMPLES; i++) {
      const sharpest = Math.max(BEND_MOST, Math.abs(rests[i]));
      bend[i] = Math.min(sharpest, Math.max(-sharpest, rests[i] + bend[i])) - rests[i];
      sum += bend[i];
      turn[i] = sum;
      xs[i + 1] = xs[i] + arm.step[i] * Math.cos(arm.angle[i] + sum);
      ys[i + 1] = ys[i] + arm.step[i] * Math.sin(arm.angle[i] + sum);
    }
    let ex = tx - xs[SAMPLES], ey = ty - ys[SAMPLES];
    const off = Math.hypot(ex, ey);
    if (off < 1 || round === ROUNDS) break;
    ex *= Math.min(1, ROUND_MOST / off);
    ey *= Math.min(1, ROUND_MOST / off);
    // The least bending that moves the tip by that much (damped least squares): what each step moves it by is the
    // tip's distance from that step, turned a quarter.
    let xx = 2000, xy = 0, yy = 2000;
    for (let i = 0; i < SAMPLES; i++) {
      const jx = ys[i] - ys[SAMPLES], jy = xs[SAMPLES] - xs[i];
      xx += gives[i] * jx * jx;
      xy += gives[i] * jx * jy;
      yy += gives[i] * jy * jy;
    }
    const whole = xx * yy - xy * xy;
    const px = (yy * ex - xy * ey) / whole, py = (xx * ey - xy * ex) / whole;
    for (let i = 0; i < SAMPLES; i++) bend[i] += gives[i] * ((ys[i] - ys[SAMPLES]) * px + (xs[SAMPLES] - xs[i]) * py);
  }
  return turn;
}

// The arm nearest a point in the symbol's units, by whichever part of it comes nearest: the one that grabs at it.
export function armToward(x: number, y: number): number {
  const far = SPINES.map((line) => Math.min(...line.slice(2).map(([px, py]) => Math.hypot(x - px, y - py))));
  return far.indexOf(Math.min(...far));
}

export interface Octopus {
  // Draw the octopus at time t (seconds) with the given energy; an energy below 0 draws the symbol as it is.
  draw: (t: number, energy: number) => void;
  // The nearest arm reaches out for a point in the symbol's units, and draws back, starting at time t (the clock draw
  // is given).
  grab: (x: number, y: number, t: number) => void;
  points: number;
  // Points of the symbol at rest, which move as its paths do: what the skin is drawn on (skin.ts).
  sheet: (xs: number[], ys: number[]) => Sheet;
}

export function createOctopus(svg: SVGSVGElement): Octopus {
  const arms = SPINES.map(resample);
  const shapes = parse(svg);
  bind(shapes, arms);
  const turn = new Float32Array(SAMPLES + 1);
  const qx = arms.map(() => new Float32Array(SAMPLES + 1));
  const qy = arms.map(() => new Float32Array(SAMPLES + 1));
  const rot = arms.map(() => new Float32Array(SAMPLES + 1));
  // The arms that are reaching: when each set out, the bend it goes to, and the bend it left from when it was already
  // out. Each arm has its own, so a second click never pulls the first arm back in one frame.
  const reaching = new Map<number, { at: number; to: Float32Array; from: Float32Array | null }>();
  // The time and the energy it was last drawn at.
  let drawn = 0, lively = 0;

  function grab(x: number, y: number, t: number): void {
    const a = armToward(x, y);
    reaching.set(a, { at: t, to: reachFor(arms[a], x, y), from: reaching.has(a) ? rot[a].slice() : null });
  }

  // Where one bound point of the artwork is now.
  function moved(shape: Points, p: number, t: number, energy: number): [number, number] {
    let x = shape.xs[p], y = shape.ys[p];
    const pull = shape.pull[p];
    if (pull > 0) {
      let nx = 0, ny = 0;
      for (let k = 0; k < NEAR; k++) {
        const share = shape.share[p * NEAR + k];
        if (!share) continue;
        const a = shape.arm[p * NEAR + k], i = shape.at[p * NEAR + k];
        const r = rot[a][i], cos = Math.cos(r), sin = Math.sin(r);
        const ox = shape.ox[p * NEAR + k], oy = shape.oy[p * NEAR + k];
        nx += share * (qx[a][i] + ox * cos - oy * sin);
        ny += share * (qy[a][i] + ox * sin + oy * cos);
      }
      x += (nx - x) * pull;
      y += (ny - y) * pull;
    }
    const [mx, my] = mantle(shape.xs[p], shape.ys[p], t, energy);
    return [x + mx, y + my];
  }

  // Draw the octopus at time t with the given energy. energy < 0 draws the symbol as it is.
  function draw(t: number, energy: number): void {
    const still = energy < 0;
    for (let a = 0; a < arms.length; a++) {
      const arm = arms[a];
      if (still) turn.fill(0);
      else turns(a, t, energy, turn);
      qx[a][0] = arm.pts[0][0];
      qy[a][0] = arm.pts[0][1];
      const reach = still ? undefined : reaching.get(a);
      const since = reach ? t - reach.at : 0, out = grabAt(since);
      if (since >= GRAB_OUT + GRAB_TOUCH + GRAB_BACK) reaching.delete(a);
      for (let i = 0; i < SAMPLES; i++) {
        if (reach && out) {
          const home = reach.from && since < GRAB_OUT ? reach.from[i] : turn[i];
          turn[i] = home + (reach.to[i] - home) * out;
        } else if (reach?.from && since <= 0) turn[i] = reach.from[i];
        rot[a][i] = turn[i];
        const angle = arm.angle[i] + turn[i];
        qx[a][i + 1] = qx[a][i] + arm.step[i] * Math.cos(angle);
        qy[a][i + 1] = qy[a][i] + arm.step[i] * Math.sin(angle);
      }
      rot[a][SAMPLES] = turn[SAMPLES - 1];
    }
    drawn = t;
    lively = energy;
    for (const shape of shapes) {
      const { xs, ys, ops } = shape;
      let d = "", p = 0;
      for (const [op, count] of ops) {
        if (op === "Z") {
          d += "Z";
          continue;
        }
        d += op;
        for (let n = 0; n < count; n++, p++) {
          const [x, y] = still ? [xs[p], ys[p]] : moved(shape, p, t, energy);
          d += (n ? " " : "") + decimal(x, 1) + " " + decimal(y, 1);
        }
      }
      shape.path.setAttribute("d", d);
    }
  }
  function sheet(xs: number[], ys: number[]): Sheet {
    const points = unbound(Float32Array.from(xs), Float32Array.from(ys));
    bind([points], arms);
    const now = new Float32Array(xs.length * 2);
    const move = () => {
      for (let p = 0; p < xs.length; p++) now.set(moved(points, p, drawn, lively), 2 * p);
    };
    return { now, move };
  }
  return { draw, grab, sheet, points: shapes.reduce((n, s) => n + s.xs.length, 0) };
}

// The whole splash on a timeline: the arms flail, settle, and keep a slow sway.
export const FLAIL_SECONDS = 2.8;
export const SETTLE_SECONDS = 1.6;

export function energyAt(seconds: number): number {
  if (seconds < FLAIL_SECONDS) return 1;
  const u = Math.min(1, (seconds - FLAIL_SECONDS) / SETTLE_SECONDS);
  return 1 - u * u * (3 - 2 * u);
}
