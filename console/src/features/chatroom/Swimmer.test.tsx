import { MantineProvider } from "@mantine/core";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { bringToLife } from "../../brand/alive";
import { armSpeed, createOctopus } from "../../brand/octopus";
import symbol from "../../brand/octopus.svg?raw";
import { course, Swimmer } from "./Swimmer";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

test("a leg picks its course once, turns early, rests, then swims back, even after a resize", () => {
  const random = vi.fn(() => 0);
  const at = course(random);
  const draws = random.mock.calls.length;
  expect(at(0, 166, 80).x).toBe(35);
  expect(at(1.06, 166, 80).tilt).toBeCloseTo(8);
  expect(at(1.06, 262, 80).x).toBeCloseTo(85.88);
  expect(at(1.06, 40, 80)).toEqual({ x: 20, y: 40, tilt: 0, stroke: 0 });
  const rest = at(2.2, 166, 80);
  expect(rest.x).toBeCloseTo(85.88);
  expect(rest.stroke).toBe(0);
  expect(at(2.95, 166, 80)).toEqual(rest);
  expect(random).toHaveBeenCalledTimes(draws);
  at(3.2, 166, 80);
  expect(random.mock.calls.length).toBeGreaterThan(draws);
  const returning = at(3.76, 486, 80);
  expect(returning.x).toBeLessThan(243);
  expect(returning.stroke).toBe(1);
});

test.each([0, 0.9])("bubbles trail behind the swimmer, rise from their release point and fade at rest (course %s)", (seed) => {
  let frame!: FrameRequestCallback;
  vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => { frame = cb; return 1; });
  vi.spyOn(performance, "now").mockReturnValue(0);
  vi.spyOn(Math, "random").mockReturnValue(seed);
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(300);
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(80);
  const page = render(<MantineProvider><Swimmer /></MantineProvider>);
  const wake = page.container.querySelector(".chat-wake")!;
  expect(wake.getAttribute("aria-hidden")).toBe("true");
  const [first, second] = wake.querySelectorAll<HTMLElement>(".splash-bubble");
  frame(1000);
  const point = first.style.left;
  frame(1300);
  const early = first.style.transform;
  frame(1600);
  expect(first.style.left).toBe(point);
  const distance = parseFloat(second.style.left) - parseFloat(point);
  const drift = parseFloat(first.style.transform.split("(")[1]);
  expect(drift * distance).toBeLessThan(0);
  expect(parseFloat(first.style.transform.split(",")[1])).toBeLessThan(parseFloat(early.split(",")[1]));
  expect(Number(first.style.opacity)).toBeGreaterThan(0);
  expect(Number(second.style.opacity)).toBeGreaterThan(0);
  frame(6500);
  expect(first.style.opacity).toBe("0");
  expect(second.style.opacity).toBe("0");
});

test("clicking the octopus freezes and resumes its stroke and bubble trail on the same frame", () => {
  let frame: FrameRequestCallback | undefined;
  vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => { frame = cb; return 1; });
  vi.stubGlobal("cancelAnimationFrame", () => { frame = undefined; });
  vi.spyOn(performance, "now").mockReturnValue(0);
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(1400);
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(80);
  render(<MantineProvider><Swimmer /></MantineProvider>);
  const swimmer = screen.getByRole("button", { name: "Pause swimming" });
  const path = swimmer.querySelector("svg path")!;
  const reference = document.createElement("div");
  reference.innerHTML = symbol;
  createOctopus(reference.querySelector("svg")!).draw(10, 1, armSpeed(1) * 10);
  frame!(9700);
  frame!(10_000);
  const arms = path.getAttribute("d");
  const position = swimmer.style.transform;
  const bubble = document.querySelector<HTMLElement>(".chat-wake span")!;
  const trail = bubble.style.cssText;
  expect(Number(bubble.style.opacity)).toBeGreaterThan(0);
  expect(arms).toBe(reference.querySelector("path")!.getAttribute("d"));
  fireEvent.click(path);
  expect(frame).toBeUndefined();
  expect(screen.getByRole("button", { name: "Resume motion" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Resume swimming" }));
  frame!(40_000);
  expect(swimmer.style.transform).toBe(position);
  expect(path.getAttribute("d")).toBe(arms);
  expect(bubble.style.cssText).toBe(trail);
  frame!(40_200);
  expect(swimmer.style.transform).not.toBe(position);
  expect(path.getAttribute("d")).not.toBe(arms);
  expect(bubble.style.cssText).not.toBe(trail);
});

test("each side of the swimmer reaches well past a resting curl during a stroke", () => {
  const node = document.createElement("div");
  node.innerHTML = symbol;
  const animal = createOctopus(node.querySelector("svg")!);
  const outline = () => node.querySelector("path")!.getAttribute("d")!.match(/-?\d+(?:\.\d+)?/g)!.map(Number);
  animal.draw(0, 1, 0);
  const start = outline();
  animal.draw(0.5, 1, Math.PI);
  const end = outline();
  // A six-pixel sweep on a 56-pixel symbol. Compare the drawing, independent of its position in the lane.
  const sweep = (left: boolean) => Math.max(...start.map((x, i) =>
    i % 2 === 0 && (x < 730) === left ? Math.hypot(x - end[i], start[i + 1] - end[i + 1]) : 0));
  expect(sweep(true)).toBeGreaterThan(6 * 1418 / 56);
  expect(sweep(false)).toBeGreaterThan(6 * 1418 / 56);
});

test("a hidden tab, intersection loss and manual pause all stop the same frame clock", () => {
  let frame: FrameRequestCallback | undefined;
  let visible!: (entries: { isIntersecting: boolean }[]) => void;
  let hidden = false;
  vi.spyOn(document, "hidden", "get").mockImplementation(() => hidden);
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
  const before = tick.mock.calls[1][0];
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
  life.pause(true);
  expect(frame).toBeUndefined();
  life.pause(false);
  frame!(now + 60_000);
  expect(tick.mock.lastCall![0]).toBe(before);
  life.stop();
  expect(frame).toBeUndefined();
  document.dispatchEvent(new Event("visibilitychange"));
  expect(frame).toBeUndefined();
});

test("the switch pauses and resumes, and reduced motion keeps just the still symbol", () => {
  let reduced = false;
  const listeners = new Set<(event: { matches: boolean }) => void>();
  const change = () => listeners.forEach((notify) => notify({ matches: reduced }));
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: reduced && query.includes("reduced-motion"),
    addEventListener: (_: string, fn: (event: { matches: boolean }) => void) => { if (query.includes("reduced-motion")) listeners.add(fn); },
    removeEventListener: (_: string, fn: (event: { matches: boolean }) => void) => { listeners.delete(fn); },
    addListener() {}, removeListener() {},
  }));
  const page = render(<MantineProvider><Swimmer /></MantineProvider>);
  fireEvent.click(screen.getByRole("button", { name: "Pause motion" }));
  expect(screen.getByRole("button", { name: "Resume swimming" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Resume motion" }));
  reduced = true;
  act(() => change());
  expect(screen.queryByRole("button")).toBeNull();
  expect(page.container.querySelector('.chat-lane[aria-hidden="true"] svg')).toBeTruthy();
  expect(page.container.querySelector(".chat-wake")).toBeNull();
  reduced = false;
  act(() => change());
  expect(screen.getByRole("button", { name: "Pause motion" })).toBeTruthy();
});
