import { act, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { NAME, Splash, TAGLINE, NAME_AT, TAGLINE_AT } from "./Splash";
import { bringToLife, nearBox } from "./alive";
import { armToward, createOctopus, energyAt, FLAIL_SECONDS, SETTLE_SECONDS, SPINES, SWIPE_BACK, SWIPE_HOLD, SWIPE_OUT, swipeAt } from "./octopus";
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

test("the arms move and the head holds still", () => {
  const still = drawn(), moving = drawn();
  createOctopus(still).draw(0, -1);
  createOctopus(moving).draw(1.3, 1);
  const a = numbers(still), b = numbers(moving);

  let most = 0, headMost = 0;
  for (let i = 0; i < a.length; i += 2) {
    const moved = Math.hypot(b[i] - a[i], b[i + 1] - a[i + 1]);
    most = Math.max(most, moved);
    // The top of the head: well above where any arm starts.
    if (a[i + 1] < 420) headMost = Math.max(headMost, moved);
  }
  expect(most).toBeGreaterThan(40);
  expect(headMost).toBeLessThan(0.11);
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

test("a click near the octopus swipes the arm nearest it, which reaches out and comes back", () => {
  expect(swipeAt(0)).toBe(0);
  expect(swipeAt(SWIPE_OUT + SWIPE_HOLD / 2)).toBe(1);
  expect(swipeAt(SWIPE_OUT + SWIPE_HOLD + SWIPE_BACK + 0.01)).toBe(0);
  // Far down and left: a lower-left arm; far right: a right-hand arm.
  expect(armToward(100, 1300)).toBeLessThan(4);
  expect(armToward(1400, 700)).toBeGreaterThanOrEqual(4);

  const rest = drawn(), swiping = drawn();
  createOctopus(rest).draw(5, 0);
  const octopus = createOctopus(swiping);
  octopus.swipe(-400, 1400, 5);
  octopus.draw(5 + SWIPE_OUT + SWIPE_HOLD / 2, 0);
  const a = numbers(rest), b = numbers(swiping);
  let most = 0;
  for (let i = 0; i < a.length; i += 2) most = Math.max(most, Math.hypot(b[i] - a[i], b[i + 1] - a[i + 1]));
  expect(most).toBeGreaterThan(100);

  const box = { left: 100, top: 100, width: 200, height: 200 };
  expect(nearBox(box, 50, 150)).toBe(true);
  expect(nearBox(box, 450, 150)).toBe(false);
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
