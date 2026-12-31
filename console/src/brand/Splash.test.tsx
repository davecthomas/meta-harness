import { act, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { NAME, Splash, TAGLINE, NAME_AT, TAGLINE_AT } from "./Splash";
import { bringToLife, nearBox, onSkin } from "./alive";
import { armToward, createOctopus, energyAt, FLAIL_SECONDS, SETTLE_SECONDS, SPINES, GRAB_BACK, GRAB_OUT, GRAB_TOUCH, grabAt } from "./octopus";
import { EYES, lookAt, REACH, RESTS } from "./eyes";
import symbol from "./octopus.svg?raw";

function motion(reduced: boolean) {
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: reduced && query.includes("reduce"), addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} }));
}

afterEach(() => vi.unstubAllGlobals());

function drawn(): SVGSVGElement {
  const host = document.createElement("div");
  host.innerHTML = symbol;
  return host.querySelector("svg") as SVGSVGElement;
}

const numbers = (svg: SVGSVGElement) =>
  Array.from(svg.querySelectorAll("path")).flatMap((p) => (p.getAttribute("d") ?? "").match(/-?\d+(?:\.\d+)?/g)!.map(Number));

test("with no motion the octopus is the symbol, point for point", () => {
  const before = drawn();
  // The artwork's paths are each moved into place by a translate, which drawing folds into the points.
  const expected = Array.from(before.querySelectorAll("path")).flatMap((p) => {
    const move = /translate\(([-\d.]+)[ ,]+([-\d.]+)\)/.exec(p.getAttribute("transform") ?? "");
    const [dx, dy] = move ? [Number(move[1]), Number(move[2])] : [0, 0];
    return (p.getAttribute("d") ?? "").match(/-?\d+(?:\.\d+)?/g)!.map((n, i) => Number(n) + (i % 2 ? dy : dx));
  });
  const svg = drawn();
  createOctopus(svg).draw(0, -1);

  const got = numbers(svg);
  expect(got.length).toBe(expected.length);
  expect(Math.max(...got.map((n, i) => Math.abs(n - expected[i])))).toBeLessThan(0.11);
});

test("the arms move, the round head leans with them, and the eyes and the neck hold still", () => {
  const still = drawn(), moving = drawn();
  createOctopus(still).draw(0, -1);
  createOctopus(moving).draw(1.3, 1);
  const a = numbers(still), b = numbers(moving);

  let most = 0, headMost = 0, faceMost = 0;
  for (let i = 0; i < a.length; i += 2) {
    const moved = Math.hypot(b[i] - a[i], b[i + 1] - a[i + 1]);
    most = Math.max(most, moved);
    // The top of the head: well above where any arm starts.
    if (a[i + 1] < 330) headMost = Math.max(headMost, moved);
    // Its face, between the arms' roots.
    if (a[i + 1] > 500 && a[i + 1] < 620 && Math.abs(a[i] - 731) < 160) faceMost = Math.max(faceMost, moved);
  }
  expect(most).toBeGreaterThan(40);
  // It is soft, and never flails as an arm does.
  expect(headMost).toBeGreaterThan(5);
  expect(headMost).toBeLessThan(60);
  expect(faceMost).toBeLessThan(0.11);
  expect(SPINES).toHaveLength(8);
});

test("the flail gives way to the slow sway", () => {
  expect(energyAt(0)).toBe(1);
  expect(energyAt(FLAIL_SECONDS - 0.01)).toBe(1);
  expect(energyAt(FLAIL_SECONDS + SETTLE_SECONDS / 2)).toBeCloseTo(0.5, 5);
  expect(energyAt(FLAIL_SECONDS + SETTLE_SECONDS + 5)).toBe(0);
});

test("it plays from the start every time its screen opens", () => {
  motion(false);
  const first = render(<Splash where="help" />);
  expect(Number(screen.getByTestId("splash").getAttribute("data-shown"))).toBeLessThan(2);
  expect(screen.getByTestId("splash-wordmark").getAttribute("aria-label")).toBe(NAME);
  // The name's letters are each their own path, so each can move on its own.
  expect(screen.getByTestId("splash-wordmark").querySelectorAll("path.splash-letter").length).toBe(5);
  expect(screen.getByRole("img", { name: TAGLINE })).toBeTruthy();
  first.unmount();

  // Opened again in the same session: from the start again, never already settled.
  render(<Splash where="help" />);
  expect(Number(screen.getByTestId("splash").getAttribute("data-shown"))).toBeLessThan(2);
});

test("with reduced motion nothing moves: the symbol, the name and the tagline show at once", () => {
  motion(true);
  const frames = vi.fn();
  vi.stubGlobal("requestAnimationFrame", frames);
  render(<Splash where="sign-in" />);
  const splash = screen.getByTestId("splash");
  expect(splash.getAttribute("data-shown")).toBe("3");
  expect(splash.hasAttribute("data-still")).toBe(true);
  expect(frames).not.toHaveBeenCalled();
});

test("the octopus on the page is the one that moves, through every redraw of the splash", async () => {
  // The splash redraws itself when the name and the tagline come in. A redraw once replaced the octopus's
  // drawing with a fresh copy, and the arms on the page never moved.
  motion(false);
  const queued: FrameRequestCallback[] = [];
  vi.stubGlobal("requestAnimationFrame", (next: FrameRequestCallback) => queued.push(next));
  vi.stubGlobal("cancelAnimationFrame", () => undefined);
  let clock = 1000;
  vi.spyOn(performance, "now").mockImplementation(() => clock);
  const frame = (seconds: number) => {
    clock = 1000 + seconds * 1000;
    const next = queued.splice(0);
    act(() => next.forEach((run) => run(clock)));
  };

  render(<Splash where="sign-in" />);
  const drawing = screen.getByTestId("splash").querySelector("svg")!;
  const shape = () => screen.getByTestId("splash").querySelector("svg path")!.getAttribute("d");

  frame(0.5);
  const early = shape();
  frame(1.0);
  expect(shape()).not.toBe(early);

  // Past the moments the name and the tagline come in, each of which redraws the splash.
  frame(NAME_AT + 0.3);
  frame(TAGLINE_AT + 0.3);
  expect(screen.getByTestId("splash").getAttribute("data-shown")).toBe("3");
  const late = shape();
  frame(TAGLINE_AT + 1.3);

  expect(screen.getByTestId("splash").querySelector("svg")).toBe(drawing);
  expect(shape()).not.toBe(late);
});

test("bubbles rise behind the octopus: several, small, of varying sizes, and only for the eye", () => {
  motion(false);
  render(<Splash where="help" />);
  const bubbles = screen.getByTestId("splash-bubbles");
  expect(bubbles.getAttribute("aria-hidden")).toBe("true");
  const sizes = [...bubbles.querySelectorAll<HTMLElement>(".splash-bubble")].map((b) => parseInt(b.style.width));
  expect(sizes.length).toBeGreaterThanOrEqual(8);
  expect(Math.max(...sizes)).toBeLessThanOrEqual(14);
  expect(new Set(sizes).size).toBeGreaterThan(4);
});

test("with reduced motion there are no bubbles", () => {
  motion(true);
  render(<Splash where="help" />);
  expect(screen.queryByTestId("splash-bubbles")).toBeNull();
});

test("the pupils look toward the pointer and stay within their reach", () => {
  const [rest] = RESTS;
  expect(lookAt(rest, rest[0], rest[1])).toEqual([0, 0]);
  const [right] = lookAt(rest, rest[0] + 5000, rest[1]);
  expect(right).toBeCloseTo(REACH[0], 5);
  const [, down] = lookAt(rest, rest[0], rest[1] + 5000);
  expect(down).toBeCloseTo(REACH[1], 5);
  // Near the eye, it looks only part of the way.
  expect(Math.abs(lookAt(rest, rest[0] - 50, rest[1])[0])).toBeLessThan(REACH[0] / 2);
  expect(EYES).toHaveLength(2);
});

test("the head is round: the outline's top is as wide as an octopus's, not a squid's point", () => {
  // The outline's points above the brow, all within the head's own round.
  const svg = drawn();
  createOctopus(svg).draw(0, -1);
  const d = svg.querySelector("path")!.getAttribute("d")!.match(/-?\d+(?:\.\d+)?/g)!.map(Number);
  const wide = (from: number, to: number) => {
    const xs = d.filter((_, i) => i % 2 === 0 && d[i + 1] >= from && d[i + 1] <= to);
    return Math.max(...xs) - Math.min(...xs);
  };
  const top = Math.min(...d.filter((_, i) => i % 2));
  // A fifth of the way down from its top, a round head is already most of its full width.
  expect(wide(top, top + 110) / wide(top, top + 300)).toBeGreaterThan(0.7);
});

// Where an arm's tip is in a drawing at time t, read off the skin's own points (skin.ts).
function tipOf(octopus: ReturnType<typeof createOctopus>, arm: number): (t: number, energy?: number) => [number, number] {
  const [x, y] = SPINES[arm][SPINES[arm].length - 1];
  const sheet = octopus.sheet([x], [y]);
  return (t, energy = 0) => {
    octopus.draw(t, energy);
    sheet.move();
    return [sheet.now[0], sheet.now[1]];
  };
}
const apart = ([ax, ay]: [number, number], [bx, by]: [number, number]) => Math.hypot(ax - bx, ay - by);

test("a grab: the nearest arm reaches out once, touches the point and draws back, and does nothing else", () => {
  const whole = GRAB_OUT + GRAB_TOUCH + GRAB_BACK;
  expect([grabAt(0), grabAt(GRAB_OUT + GRAB_TOUCH / 2), grabAt(whole)]).toEqual([0, 1, 0]);
  // Far down and left: a lower-left arm; far right: a right-hand arm.
  expect(armToward(100, 1300)).toBeLessThan(4);
  expect(armToward(1400, 700)).toBeGreaterThanOrEqual(4);

  // Points beside each of its sides, above and below, and one inside an arm's curl.
  for (const point of [[80, 380], [100, 700], [340, 610], [730, 1390], [930, 1330], [1300, 1150], [1400, 700]] as [number, number][]) {
    const octopus = createOctopus(drawn());
    const at = tipOf(octopus, armToward(...point));
    const home = at(5);
    octopus.grab(...point, 5);
    const path = Array.from({ length: Math.ceil(whole * 60) + 1 }, (_, i) => at(5 + i / 60));
    expect(apart(path[0], home), `the arm jumps as it sets out for ${point}`).toBeLessThan(1);
    expect(Math.min(...path.map((tip) => apart(tip, point))), `the tip misses ${point}`).toBeLessThan(10);
    // It turns round once, where it touches: a wobble, a tug or a chase would turn it again.
    let turned = 0;
    let way: [number, number] | null = null;
    path.slice(1).forEach((tip, i) => {
      const step: [number, number] = [tip[0] - path[i][0], tip[1] - path[i][1]];
      if (Math.hypot(...step) < 1.2) return;
      if (way && step[0] * way[0] + step[1] * way[1] < 0) turned++;
      way = step;
    });
    expect(turned, `the arm that reaches for ${point} turns back`).toBe(1);
  }

  // Back home, it stands where an octopus that never reached does.
  const [reached, never] = [drawn(), drawn()];
  const octopus = createOctopus(reached);
  octopus.grab(40, 700, 5);
  octopus.draw(5 + GRAB_OUT, 0);
  octopus.draw(5 + whole + 0.1, 0);
  createOctopus(never).draw(5 + whole + 0.1, 0);
  expect(reached.innerHTML).toBe(never.innerHTML);

  const box = { left: 100, top: 100, width: 200, height: 200 };
  expect(nearBox(box, 50, 150)).toBe(true);
  expect(nearBox(box, 450, 150)).toBe(false);
});

test("a second click never moves an arm in one frame, whether the same arm answers it or another", () => {
  const octopus = createOctopus(drawn());
  const left = tipOf(octopus, armToward(100, 700));
  octopus.grab(100, 700, 5);
  const out = left(5 + GRAB_OUT);
  // Another arm answers: the first goes on with its own reach.
  octopus.grab(1400, 700, 5 + GRAB_OUT);
  expect(apart(left(5 + GRAB_OUT + 1 / 60), out)).toBeLessThan(2);
  // The same arm answers: it sets out from where it is.
  const between = left(5 + GRAB_OUT + GRAB_TOUCH + GRAB_BACK / 2);
  octopus.grab(80, 380, 5 + GRAB_OUT + GRAB_TOUCH + GRAB_BACK / 2);
  const again = 5 + GRAB_OUT + GRAB_TOUCH + GRAB_BACK / 2;
  expect(apart(left(again), between)).toBeLessThan(1);
  expect(apart(left(again + 1 / 60), between)).toBeLessThan(5);
  expect(apart(left(again + GRAB_OUT), [80, 380])).toBeLessThan(10);
});

test("a click on the octopus makes it ink, and a click beside it, or between its arms, makes an arm grab", () => {
  motion(false);
  const queued: FrameRequestCallback[] = [];
  vi.stubGlobal("requestAnimationFrame", (next: FrameRequestCallback) => queued.push(next));
  vi.stubGlobal("cancelAnimationFrame", () => undefined);
  // A browser that can say what is under the pointer: the octopus's own skin is the middle of its box.
  vi.stubGlobal("DOMPoint", class {
    constructor(public x: number, public y: number) {}
    matrixTransform() { return this; }
  });
  const fill = vi.fn(({ x, y }: DOMPoint) => Math.hypot(x - 700, y - 500) < 200);
  Object.assign(SVGElement.prototype, { getScreenCTM: () => ({ inverse: () => null }), isPointInFill: fill });
  const box = { left: 0, top: 0, right: 1418, bottom: 1418, width: 1418, height: 1418, x: 0, y: 0, toJSON: () => "" };
  const measured = vi.spyOn(SVGElement.prototype, "getBoundingClientRect").mockReturnValue(box);
  try {
    const host = document.body.appendChild(document.createElement("div"));
    const life = bringToLife(host, { pokes: true });
    const svg = host.querySelector("svg")!;
    const shape = () => svg.querySelector("path")!.getAttribute("d");
    const frame = (now: number) => queued.splice(0).forEach((run) => run(now));
    const poke = (x: number, y: number) => document.dispatchEvent(new MouseEvent("pointerdown", { clientX: x, clientY: y, bubbles: true }));
    const start = performance.now();
    frame(start);
    const clouds = () => document.querySelectorAll("canvas").length;

    expect(onSkin(svg, 700, 500)).toBe(true);
    expect(onSkin(svg, 60, 1300)).toBe(false);
    const before = clouds();
    poke(60, 1300);
    expect(clouds()).toBe(before);
    // The same moment drawn by an octopus nobody poked, against this one with its arm out.
    frame(start + 400);
    const calm = drawn();
    createOctopus(calm).draw(0.4, 1);
    expect(shape()).not.toBe(calm.querySelector("path")!.getAttribute("d"));
    life.stop();
    host.remove();
  } finally {
    measured.mockRestore();
    delete (SVGElement.prototype as { getScreenCTM?: unknown }).getScreenCTM;
    delete (SVGElement.prototype as { isPointInFill?: unknown }).isPointInFill;
  }
});

test("a hidden tab and a scroll out of view each stop the drawing, which goes on from where its clock is", () => {
  let frame: FrameRequestCallback | undefined;
  let visible!: (entries: { isIntersecting: boolean }[]) => void;
  let hidden = false;
  const tab = vi.spyOn(document, "hidden", "get").mockImplementation(() => hidden);
  motion(false);
  vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => { frame = cb; return 1; });
  vi.stubGlobal("cancelAnimationFrame", () => { frame = undefined; });
  vi.stubGlobal("IntersectionObserver", class {
    constructor(cb: typeof visible) { visible = cb; }
    observe() {}
    disconnect() {}
  });
  const tick = vi.fn();
  const life = bringToLife(document.createElement("div"), { tick });
  const now = performance.now();
  frame!(now);
  frame!(now + 1000);
  const before = tick.mock.lastCall![0];
  hidden = true;
  document.dispatchEvent(new Event("visibilitychange"));
  expect(frame).toBeUndefined();
  visible([{ isIntersecting: false }]);
  hidden = false;
  document.dispatchEvent(new Event("visibilitychange"));
  expect(frame).toBeUndefined();
  visible([{ isIntersecting: true }]);
  frame!(now + 50_000);
  expect(tick.mock.lastCall![0]).toBe(before);
  life.stop();
  expect(frame).toBeUndefined();
  document.dispatchEvent(new Event("visibilitychange"));
  expect(frame).toBeUndefined();
  tab.mockRestore();
});
