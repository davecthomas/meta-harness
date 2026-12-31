import { decimal } from "../display";
import type { Sheet } from "./skin";

// The name's letters spawned by the octopus: each comes out from under its body, small, and swims out to its
// place in the word, writhing as the octopus's arms do, then settles into the exact shape of the wordmark.
//
// Each letter is one closed outline, a little tentacle of a shape. It is sampled into points along its edge, and
// each frame bends those points: the letter curls and uncurls from its base as an arm does, a ripple runs along
// its edge, and the whole of it swims from the spawn point to its own place, growing as it goes. The writhing
// dies down as it arrives, but never quite stops: like the octopus's own arms, the letters keep a faint wriggle,
// small enough that the word stays the wordmark to read.

// When each letter starts after the one before it, how long it takes to arrive, and how fast it writhes.
export const LETTER_GAP_SECONDS = 0.22;
export const LETTER_SECONDS = 2.6;
const WRITHE = 8.5;
// How much a letter still writhes once it has arrived: a faint wriggle, as the octopus's arms keep. And how slowly.
const IDLE = 0.06;
const IDLE_PACE = 0.32;
// How many points each letter's edge is sampled into.
const SAMPLES = 260;

type Point = [number, number];

// How a letter is bent and where it has swum to, at one moment: what each of its points is moved by.
interface Pose {
  writhe: number;
  clock: number;
  now: Point;
  size: number;
  ripples: number;
}

interface Letter {
  path: SVGPathElement;
  pose: Pose | null;
  rest: string;
  points: Point[];
  box: { left: number; right: number; top: number };
  center: Point;
  base: number;
  height: number;
  phase: number;
}

/** How long the whole word takes to spawn: the last letter's start, and its swim. */
export function spawnSeconds(letters: number): number {
  return (letters - 1) * LETTER_GAP_SECONDS + LETTER_SECONDS;
}

const clamp = (x: number) => Math.min(1, Math.max(0, x));
const easeOut = (t: number) => 1 - (1 - t) ** 3;

/**
 * Gets the letters ready to spawn from `from`, a point in the word's own units (under the octopus's body).
 * Returns what draws them `seconds` after they start, and whether they have all arrived. Once they have, it
 * goes on drawing their faint wriggle for as long as it is called. Null where the browser
 * cannot measure a path (a test's): the letters then stay at rest. `sheet` is for the skin (skin.ts): points of the
 * word at rest, which move as the letter nearest each does.
 */
export function spawner(paths: SVGPathElement[], from: Point): { draw: (seconds: number) => boolean; sheet: (xs: number[], ys: number[]) => Sheet } | null {
  if (!paths.length || typeof paths[0].getTotalLength !== "function") return null;
  let letters: Letter[];
  try {
    letters = paths.map((path, i) => {
      const total = path.getTotalLength();
      const points: Point[] = [];
      for (let s = 0; s < SAMPLES; s++) {
        const at = path.getPointAtLength((total * s) / SAMPLES);
        points.push([at.x, at.y]);
      }
      const box = path.getBBox();
      return {
        path,
        pose: null,
        rest: path.getAttribute("d") ?? "",
        points,
        box: { left: box.x, right: box.x + box.width, top: box.y },
        center: [box.x + box.width / 2, box.y + box.height / 2],
        base: box.y + box.height,
        height: box.height,
        phase: i * 1.9,
      };
    });
  } catch {
    return null;
  }
  if (!letters.every((l) => l.height > 0)) return null;

  const draw = (seconds: number): boolean => {
    let done = true;
    letters.forEach((letter, i) => {
      const t = clamp((seconds - i * LETTER_GAP_SECONDS) / LETTER_SECONDS);
      if (t < 1) done = false;
      if (t <= 0) {
        letter.path.style.opacity = "0";
        return;
      }
      const go = easeOut(t);
      // How much it still writhes: all of it as it leaves the octopus, falling to a faint wriggle as it arrives,
      // which it keeps, slower.
      const writhe = IDLE + (1 - IDLE) * (1 - t) ** 1.5;
      const pace = t < 1 ? 1 : IDLE_PACE;
      const clock = seconds * WRITHE * pace + letter.phase;
      const h = letter.height;
      // Where its middle is now: from the spawn point to its place, swimming in a curve, wriggling side to side.
      const [cx, cy] = letter.center;
      const travel: Point = [from[0] + (cx - from[0]) * go, from[1] + (cy - from[1]) * go];
      const side = Math.sin(clock * 0.6) * h * 0.35 * (t < 1 ? writhe : 0);
      const dx = cx - from[0];
      const dy = cy - from[1];
      const run = Math.hypot(dx, dy) || 1;
      const now: Point = [travel[0] + (-dy / run) * side, travel[1] + (dx / run) * side];
      // Small as it is spawned, its full size as it arrives.
      const size = 0.12 + 0.88 * go;
      letter.pose = { writhe, clock, now, size, ripples: t < 1 ? writhe : writhe * 0.4 };
      const d = letter.points
        .map((point, k) => {
          const [x, y] = posed(letter, point, k);
          return `${decimal(x, 1)} ${decimal(y, 1)}`;
        })
        .join("L");
      letter.path.setAttribute("d", `M${d}Z`);
      letter.path.style.opacity = String(clamp(t * 8));
    });
    return done;
  };
  const sheet = (xs: number[], ys: number[]): Sheet => {
    // Each point goes with the letter whose edge is nearest, and with the ripple at that place on the edge.
    const near = xs.map((x, p) => {
      let best = Infinity, letter = letters[0], edge = 0;
      for (const one of letters) {
        // A letter whose whole box is farther than the nearest edge found has no nearer one.
        const { left, right, top } = one.box;
        if (Math.hypot(Math.max(left - x, 0, x - right), Math.max(top - ys[p], 0, ys[p] - one.base)) >= best) continue;
        one.points.forEach(([px, py], k) => {
          const away = Math.hypot(x - px, ys[p] - py);
          if (away < best) [best, letter, edge] = [away, one, k];
        });
      }
      return { letter, edge };
    });
    const now = new Float32Array(xs.length * 2);
    const move = () => near.forEach(({ letter, edge }, p) => now.set(posed(letter, [xs[p], ys[p]], edge), 2 * p));
    return { now, move };
  };
  return { draw, sheet };
}

// Where a point of a letter is, as the letter was last drawn. `edge`: the place on its edge whose ripple moves it.
function posed({ pose, center, base, height }: Letter, [px, py]: Point, edge: number): Point {
  if (!pose) return [px, py];
  const { writhe, clock, now, size, ripples } = pose;
  const [cx, cy] = center;
  // How far up the letter this point is, from its base: an arm bends most at its free end.
  const up = clamp((base - py) / height);
  // The whole letter curls one way and the other from its base, as an arm does.
  const bend = writhe * 0.85 * Math.sin(clock + up * 2.4) * up ** 1.4;
  const ox = px - cx;
  const oy = py - base;
  // A ripple runs along its edge, as along an arm's.
  const ripple = ripples * height * 0.05 * Math.sin((edge / SAMPLES) * Math.PI * 14 - clock * 1.7);
  const x = cx + ox * Math.cos(bend) - oy * Math.sin(bend) + ripple;
  const y = base + ox * Math.sin(bend) + oy * Math.cos(bend) + ripple * 0.6;
  // Swum to where it is now, at the size it is now.
  return [now[0] + (x - cx) * size, now[1] + (y - cy) * size];
}
