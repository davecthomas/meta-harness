// How far each place in a drawing is from where a charge enters it, measured through the drawing, so the charge runs
// down the head and out along each arm and never jumps a gap between two arms.

// The least alpha that counts as part of the drawing.
const INSIDE = 100;
// The steps from one place to the next, each with its length.
const STEPS = [
  [1, 0], [-1, 0], [0, 1], [0, -1], [1, 1], [1, -1], [-1, 1], [-1, -1],
  [2, 1], [1, 2], [-2, 1], [-1, 2], [2, -1], [1, -2], [-2, -1], [-1, -2],
].map(([x, y]) => [x, y, Math.hypot(x, y)]);
// How finely the places still to visit are kept in order.
const PER_STEP = 4;
// How far past its edge the drawing's values reach, so nothing fades at the edge.
const MARGIN = 6;

// alpha: the drawing, width by height, 0 to 255. start: where the charge enters, or null for the left edge.
// The answer is 0 where it enters and 1 where it leaves. Parts the start cannot reach, such as the letters beside
// the octopus, come after it, from left to right: the octopus then takes `first` of the whole.
export function flowOf(alpha: ArrayLike<number>, width: number, height: number, start: [number, number] | null, first = 0.55): Float32Array {
  const far = new Float32Array(width * height).fill(Infinity);
  let most = 0;
  if (start) {
    const from = nearest(alpha, width, height, start);
    const waiting: number[][] = [];
    // Every step is longer than a group of `waiting` spans, so a place's length is final once it is taken up. Each is
    // taken up once: a length is rounded as it is kept, and without this the same places were put back without end.
    const done = new Uint8Array(far.length);
    if (from >= 0) {
      far[from] = 0;
      waiting[0] = [from];
    }
    for (let at = 0; at < waiting.length; at++) {
      for (const i of waiting[at] ?? []) {
        if (done[i]) continue;
        done[i] = 1;
        most = Math.max(most, far[i]);
        const x = i % width, y = Math.floor(i / width);
        for (const [dx, dy, length] of STEPS) {
          const nx = x + dx, ny = y + dy;
          if (nx < 0 || ny < 0 || nx >= width || ny >= height) continue;
          const j = ny * width + nx;
          if (done[j] || alpha[j] < INSIDE || far[i] + length >= far[j]) continue;
          far[j] = far[i] + length;
          (waiting[Math.floor(far[j] * PER_STEP)] ??= []).push(j);
        }
      }
    }
  }
  // What the charge did not reach, from left to right.
  let left = width, right = 0;
  for (let i = 0; i < far.length; i++) {
    if (alpha[i] < INSIDE || far[i] < Infinity) continue;
    left = Math.min(left, i % width);
    right = Math.max(right, i % width);
  }
  const share = right < left ? 1 : most ? first : 0;
  let edge: number[] = [];
  for (let i = 0; i < far.length; i++) {
    if (alpha[i] < INSIDE) continue;
    far[i] = far[i] < Infinity ? (share * far[i]) / (most || 1) : share + ((1 - share) * ((i % width) - left)) / (right - left || 1);
    edge.push(i);
  }
  for (let ring = 0; ring < MARGIN; ring++) {
    const more: number[] = [];
    for (const i of edge) {
      for (const j of [i - 1, i + 1, i - width, i + width]) {
        if (j < 0 || j >= far.length || far[j] < Infinity) continue;
        far[j] = far[i];
        more.push(j);
      }
    }
    edge = more;
  }
  return far.map((value) => (value < Infinity ? value : 1));
}

// The place in the drawing nearest a point, or -1 when nothing is drawn.
function nearest(alpha: ArrayLike<number>, width: number, height: number, [x, y]: [number, number]): number {
  let found = -1, best = Infinity;
  for (let i = 0; i < width * height; i++) {
    if (alpha[i] < INSIDE) continue;
    const away = Math.hypot((i % width) - x, Math.floor(i / width) - y);
    if (away < best) {
      best = away;
      found = i;
    }
  }
  return found;
}
