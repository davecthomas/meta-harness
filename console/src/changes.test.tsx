import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { changeOf, changesUrl, reopenAfter, SETTLE_MS, useChanges } from "./changes";
import { read, retries, type Read } from "./client";
import { DOWN_MS, forget, LATE_AFTER_MS, useData, useLate } from "./data";
import { GOAL_CHANGED, useWorkChanged } from "./features/goals/goalSync";

class FakeStream {
  static opened: FakeStream[] = [];
  listeners: Record<string, (message: { data: string }) => void> = {};
  readyState = 1;
  onerror: (() => void) | null = null;
  onopen: (() => void) | null = null;
  constructor(public url: string) {
    FakeStream.opened.push(this);
  }
  addEventListener(name: string, heard: (message: { data: string }) => void) {
    this.listeners[name] = heard;
  }
  close() {
    this.readyState = 2;
  }
  send(line: unknown) {
    this.listeners.event({ data: JSON.stringify(line) });
  }
}

let asked: string[] = [];
const times = (path: string) => asked.filter((p) => p === path).length;

beforeEach(() => {
  FakeStream.opened = [];
  asked = [];
  retries.baseMs = 0;
  vi.useFakeTimers();
  vi.stubGlobal("EventSource", Object.assign(FakeStream, { CLOSED: 2 }));
  vi.stubGlobal("fetch", (url: string) => {
    const path = String(url);
    if (!path.includes("stream-ticket")) asked.push(path);
    return Promise.resolve(new Response(JSON.stringify(path.includes("stream-ticket") ? { base: "https://edge.test", ticket: "t1" } : path), { status: 200 }));
  });
});

afterEach(() => {
  cleanup();
  forget();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

const SETTINGS = read<string>("/settings", { on: ["config"] });
const spend = (goal: string) => read<string>(`/goals/${goal}/spend`, { on: ["spend", "task"], goal });

function Shows({ of }: { of: Read<any> }) {
  useData(of);
  return null;
}
function Frame({ on = true, heard = () => undefined }: { on?: boolean; heard?: () => void }) {
  useChanges(on);
  useWorkChanged(heard);
  return <p data-testid="late">{useLate() ? "late" : "on time"}</p>;
}
async function opened(): Promise<FakeStream> {
  await act(() => vi.advanceTimersByTimeAsync(10));
  const stream = FakeStream.opened[FakeStream.opened.length - 1];
  act(() => stream.onopen?.());
  await act(() => vi.advanceTimersByTimeAsync(10));
  return stream;
}

test("the console opens one stream, of what changes a page, from the newest event on", async () => {
  render(<Frame />);
  await opened();
  expect(FakeStream.opened.map((s) => s.url)).toEqual([changesUrl("https://edge.test", "t1")]);
  expect(FakeStream.opened[0].url).toContain("shown=true");
  expect(FakeStream.opened[0].url).toContain("from_position=-1");
  expect(FakeStream.opened[0].url).not.toContain("event_type");
});

test("a line says the kinds it changes and the task and goal it names", () => {
  expect(changeOf({ event_type: "task_held", task_id: "t-1", goal_id: "g-1", changes: ["task", "needs"] })).toEqual({ kinds: ["task", "needs"], task: "t-1", goal: "g-1" });
  expect(changeOf({ event_type: "config_changed", task_id: null, goal_id: null, changes: ["config"] })).toEqual({ kinds: ["config"], task: null, goal: null });
  // A kind this console does not know is left out, and a line with no kinds says nothing.
  expect(changeOf({ changes: ["config", "weather"] })?.kinds).toEqual(["config"]);
  expect(changeOf({ event_type: "model_call", payload: {} })).toBeNull();
});

test("events that arrive together are told together: each read they touch is read once", async () => {
  const heard: string[] = [];
  const goal = (event: Event) => heard.push(`goal ${(event as CustomEvent<string>).detail}`);
  window.addEventListener(GOAL_CHANGED, goal);
  render(<><Frame heard={() => heard.push("work")} /><Shows of={SETTINGS} /><Shows of={spend("g-1")} /><Shows of={spend("g-2")} /></>);
  const stream = await opened();
  const before = asked.length;
  act(() => {
    stream.send({ event_type: "attempt_finished", task_id: "t-1", goal_id: "g-1", changes: ["task", "spend"] });
    stream.send({ event_type: "run_finished", task_id: "t-1", goal_id: "g-1", changes: ["task", "spend", "needs"] });
    stream.send({ event_type: "task_held", task_id: "t-2", goal_id: "g-1", changes: ["task", "needs"] });
  });
  expect(asked.length).toBe(before);
  await act(() => vi.advanceTimersByTimeAsync(SETTLE_MS + 10));
  // The goal's spend once; another goal's spend and the settings not at all.
  expect(asked.slice(before)).toEqual(["/goals/g-1/spend"]);
  // The parts not yet moved to the store hear it as before: the goal once, and the work once.
  expect(heard).toEqual(["goal g-1", "work"]);
  window.removeEventListener(GOAL_CHANGED, goal);
});

test("a change that is not the work's reads what it touches and sends no signal from before the store", async () => {
  const heard: string[] = [];
  render(<><Frame heard={() => heard.push("work")} /><Shows of={SETTINGS} /><Shows of={spend("g-1")} /></>);
  const stream = await opened();
  const before = asked.length;
  act(() => stream.send({ event_type: "config_changed", task_id: null, goal_id: null, changes: ["config"] }));
  await act(() => vi.advanceTimersByTimeAsync(SETTLE_MS + 10));
  expect(asked.slice(before)).toEqual(["/settings"]);
  expect(heard).toEqual([]);
});

test("a stream that drops is opened again, and everything shown is read once when it opens", async () => {
  render(<><Frame /><Shows of={SETTINGS} /></>);
  const first = await opened();
  expect(times("/settings")).toBe(2);
  act(() => {
    first.readyState = 2;
    first.onerror?.();
  });
  await act(() => vi.advanceTimersByTimeAsync(2100));
  expect(FakeStream.opened).toHaveLength(2);
  expect(screen.getByTestId("late").textContent).toBe("on time");
  await opened();
  expect(times("/settings")).toBe(3);
  await act(() => vi.advanceTimersByTimeAsync(4 * DOWN_MS));
  expect(times("/settings")).toBe(3);
});

test("a stream that fails is opened again at once with a new ticket, and the frame never says updates are down", async () => {
  render(<><Frame /><Shows of={SETTINGS} /></>);
  const first = await opened();
  // The browser would open it again by itself with the ticket it has, which ran out.
  act(() => first.onerror?.());
  expect(first.readyState).toBe(2);
  await act(() => vi.advanceTimersByTimeAsync(10));
  expect(FakeStream.opened).toHaveLength(2);
  await opened();
  await act(() => vi.advanceTimersByTimeAsync(LATE_AFTER_MS + 10));
  expect(screen.getByTestId("late").textContent).toBe("on time");
});

test("a stream that keeps failing is opened again less and less often", () => {
  expect([1, 2, 3, 20].map(reopenAfter)).toEqual([0, 2000, 4000, 30_000]);
});

test("a goal's page hears every change of its goal, its spend included", async () => {
  const heard: string[] = [];
  const hear = (event: Event) => heard.push((event as CustomEvent<string>).detail);
  window.addEventListener(GOAL_CHANGED, hear);
  render(<Frame />);
  const stream = await opened();
  act(() => stream.send({ event_type: "writing_checked", task_id: null, goal_id: "g-1", changes: ["spend"] }));
  await act(() => vi.advanceTimersByTimeAsync(SETTLE_MS + 10));
  window.removeEventListener(GOAL_CHANGED, hear);
  expect(heard).toEqual(["g-1"]);
});

test("an event service that does not say what changed leaves the console reading on its pace, and saying so", async () => {
  render(<><Frame /><Shows of={SETTINGS} /></>);
  const stream = await opened();
  const before = times("/settings");
  act(() => stream.send({ event_type: "task_status_changed", task_id: "t-1", payload: {} }));
  await act(() => vi.advanceTimersByTimeAsync(LATE_AFTER_MS + 10));
  expect(screen.getByTestId("late").textContent).toBe("late");
  await act(() => vi.advanceTimersByTimeAsync(DOWN_MS));
  expect(times("/settings")).toBe(before + 1);
});

test("nobody signed in opens no stream", async () => {
  render(<Frame on={false} />);
  await act(() => vi.advanceTimersByTimeAsync(10));
  expect(FakeStream.opened).toHaveLength(0);
});
