// When the octopus's skin changes, and into what. A round goes from its own purple through photographs and
// pages of Muxxy's work and back: at each change a charge runs from its crown to its arm tips, and the new look follows
// just behind it.

// What it wears, in the order of a round. "" is its own purple. The pages come in the order of
// the work: a requirements document, an editor open on code, a pull request's diff, and its checks (pages/README.md).
export const LOOKS = ["", "coral", "prd", "code", "diff", "checks", "moss", "anemone", "sand"] as const;
// What a look is, as the shader knows it (skin.frag.glsl): 0 a photograph, 1 a page, and 2 a page whose lines are done
// one after another while the octopus wears it.
const PAGES: Partial<Record<(typeof LOOKS)[number], 1 | 2>> = { prd: 1, code: 1, diff: 1, checks: 2 };
export const kindOf = (look: number): 0 | 1 | 2 => PAGES[LOOKS[look]] ?? 0;
export const isPage = (look: number): boolean => kindOf(look) > 0;
// A page scrolls while the octopus wears it, this many of its units a second.
export const SCROLL = 70;
// When the first change starts, how often they come, how long one takes to cross it, and how far behind the charge
// the color is, in seconds. Its arms have settled by the first.
export const FIRST = 3.4;
export const EVERY = 2.5;
// How much longer a page stays, so it can be read. The header's logo is too small to read, and does not wait.
export const READ = 2.5;
export const RUN = 1.5;
const LAG = 0.1;
// A second charge follows each, weaker.
const AFTER = 0.42;
const AFTER_POWER = 0.7;
// One charge with no change of color, while the arms still flail.
export const SPARK = 1;
// How much longer it stays its own purple before the next round.
const REST = 2.5;
// When each change of a round starts, counted from its first: change n ends the look at place n.
export function startsOf({ every = EVERY, read = READ }: Pace = {}): number[] {
  let at = 0;
  return LOOKS.map((_, n) => (n ? (at += every + (isPage(n) ? read : 0)) : 0));
}
/** A round's length, from the start of its first change to the moment its own purple is back all over. */
export const roundSeconds = (pace: Pace = {}): number => startsOf(pace)[LOOKS.length - 1] + (pace.run ?? RUN) + LAG + AFTER;

export interface Skin {
  // How far each charge has run, 0 at the crown and 1 past the arm tips, and how strong it is.
  charge: [number, number];
  second: [number, number];
  // How far the change of color has run, 0 to 1.
  front: number;
  // What it wears ahead of the change and behind it: places in LOOKS.
  was: number;
  next: number;
  // How far each of the two has scrolled, when it is a page: it starts at its top each time the octopus puts it on.
  scroll: [number, number];
}

export interface Pace {
  // When the first change starts, counted from the first draw.
  first?: number;
  // How far behind the octopus this part is, in seconds: the name changes once the charge has left the arm tips.
  behind?: number;
  // How long a change takes to cross it.
  run?: number;
  // No change starts before this moment: the name's letters are still arriving.
  ready?: number;
  // How often a change comes, and how much longer a page stays than a photograph.
  every?: number;
  read?: number;
}

// What the skin is doing, t seconds after the drawing came to life.
export function skinAt(t: number, pace: Pace = {}): Skin {
  const { first = FIRST, behind = 0, run = RUN, ready = 0, every = EVERY } = pace;
  const pass = (from: number, power: number): [number, number] => (t >= from && t <= from + run ? [(t - from) / run, power] : [0, 0]);
  const charged = (from: number) => ({ charge: pass(from, 1), second: pass(from + AFTER, AFTER_POWER) });
  const looks = LOOKS.length;
  const changes = startsOf(pace);
  const round = changes[looks - 1] + every + REST;
  // When change n starts, counted over every round.
  const starts = (n: number) => Math.max(first + Math.floor(n / looks) * round + changes[n % looks] + behind, ready);
  let n = Math.floor((t - first - behind) / round) * looks + looks;
  while (n >= 0 && starts(n) > t) n--;
  if (n < 0) return { ...(behind ? { charge: [0, 0], second: [0, 0] } : charged(SPARK)), front: 0, was: 0, next: 0, scroll: [0, 0] };
  const from = starts(n);
  return { ...charged(from), front: Math.min(1, Math.max(0, (t - from - LAG) / run)), was: n % looks, next: (n + 1) % looks, scroll: [(t - starts(n - 1)) * SCROLL, (t - from) * SCROLL] };
}
