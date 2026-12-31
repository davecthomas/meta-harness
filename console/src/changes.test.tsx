import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { changeOf, changesUrl, reopenAfter, RESUME_WITHIN_MS, SETTLE_MS, useChanges } from "./changes";
import { read, retries, type Read } from "./client";
import { DOWN_MS, forget, LATE_AFTER_MS, useData, useLate } from "./data";
import { useWins } from "./wins";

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
function Frame({ on = true }: { on?: boolean }) {
  useChanges(on);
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
  // When the event was made, from its time, so the live region can tell a row that changed then from an old one.
  expect(changeOf({ time_utc: "2026-12-12T10:00:00.000+00:00", task_id: "t-1", changes: ["task"] })?.at).toBe(Date.parse("2026-12-12T10:00:00Z"));
});

test("a stream opened again asks from the last event it heard, so it is told what changed meanwhile", async () => {
  render(<Frame />);
  const first = await opened();
  act(() => {
    first.send({ position: 41, task_id: "t-1", changes: ["task"] });
    first.send({ position: 42, task_id: "t-2", changes: ["task"] });
  });
  act(() => first.onerror?.());
  await opened();
  expect(FakeStream.opened).toHaveLength(2);
  expect(FakeStream.opened[1].url).toContain("from_position=42");
  expect(FakeStream.opened[1].url).toBe(changesUrl("https://edge.test", "t1", 42));
});

test("a stream down longer than it may catch up opens from the newest event, and heard nothing before it", async () => {
  render(<Frame />);
  const first = await opened();
  act(() => first.send({ position: 42, task_id: "t-1", changes: ["task"] }));
  // No ticket can be had until the bound has passed.
  let down = true;
  vi.stubGlobal("fetch", (url: string) => {
    const path = String(url);
    const answer = !path.includes("stream-ticket") ? path : down ? { detail: "down" } : { base: "https://edge.test", ticket: "t2" };
    return Promise.resolve(new Response(JSON.stringify(answer), { status: path.includes("stream-ticket") && down ? 400 : 200 }));
  });
  act(() => first.onerror?.());
  await act(() => vi.advanceTimersByTimeAsync(RESUME_WITHIN_MS + 1000));
  expect(FakeStream.opened).toHaveLength(1);
  down = false;
  await act(() => vi.advanceTimersByTimeAsync(30_000));
  expect(FakeStream.opened).toHaveLength(2);
  expect(FakeStream.opened[1].url).toContain("from_position=-1");

  // Opened from the newest and dropped at once: the next opening does not go back to the old position.
  const second = FakeStream.opened[1];
  act(() => second.onopen?.());
  act(() => second.onerror?.());
  await act(() => vi.advanceTimersByTimeAsync(10));
  expect(FakeStream.opened[2].url).toContain("from_position=-1");
});

test("events that arrive together are told together: each read they touch is read once", async () => {
  render(<><Frame /><Shows of={SETTINGS} /><Shows of={spend("g-1")} /><Shows of={spend("g-2")} /></>);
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
});

test("a win on the stream is told to the parts that follow wins, once for those that arrive together, and no other change is", async () => {
  const heard = vi.fn();
  function Follows() {
    useWins(heard);
    return null;
  }
  render(<><Frame /><Follows /></>);
  const stream = await opened();
  act(() => stream.send({ event_type: "goal_changed", goal_id: "g-1", changes: ["goal"], win: false }));
  await act(() => vi.advanceTimersByTimeAsync(SETTLE_MS + 10));
  expect(heard).not.toHaveBeenCalled();
  act(() => {
    stream.send({ event_type: "pull_request_merged", task_id: "t-1", goal_id: "g-1", changes: ["task"], win: true });
    stream.send({ event_type: "goal_met", goal_id: "g-1", changes: ["goal"], win: true });
  });
  await act(() => vi.advanceTimersByTimeAsync(SETTLE_MS + 10));
  expect(heard).toHaveBeenCalledTimes(1);
});

test("a change of another kind reads what it touches and nothing of the work", async () => {
  render(<><Frame /><Shows of={SETTINGS} /><Shows of={spend("g-1")} /></>);
  const stream = await opened();
  const before = asked.length;
  act(() => stream.send({ event_type: "config_changed", task_id: null, goal_id: null, changes: ["config"] }));
  await act(() => vi.advanceTimersByTimeAsync(SETTLE_MS + 10));
  expect(asked.slice(before)).toEqual(["/settings"]);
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

test("a change to a goal's spend alone reads that goal's spend again, and no other goal's", async () => {
  render(<><Frame /><Shows of={spend("g-1")} /><Shows of={spend("g-2")} /></>);
  const stream = await opened();
  const before = asked.length;
  act(() => stream.send({ event_type: "writing_checked", task_id: null, goal_id: "g-1", changes: ["spend"] }));
  await act(() => vi.advanceTimersByTimeAsync(SETTLE_MS + 10));
  expect(asked.slice(before)).toEqual(["/goals/g-1/spend"]);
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

test("a stream whose ticket is refused with 403 stops reconnecting instead of looping", async () => {
  let ticketCalls = 0;
  let ticketStatus = 200;
  vi.stubGlobal("fetch", (url: string) => {
    const path = String(url);
    if (path.includes("stream-ticket")) {
      ticketCalls++;
      return Promise.resolve(
        new Response(JSON.stringify(ticketStatus === 200 ? { base: "https://edge.test", ticket: "t1" } : { detail: "not allowed" }), {
          status: ticketStatus,
        }),
      );
    }
    return Promise.resolve(new Response(JSON.stringify(path), { status: 200 }));
  });

  render(<Frame />);
  const first = await opened();
  expect(ticketCalls).toBe(1);

  ticketStatus = 403;
  act(() => first.onerror?.());
  await act(() => vi.advanceTimersByTimeAsync(60_000));
  expect(ticketCalls).toBe(2);
  expect(FakeStream.opened).toHaveLength(1);
});

test("a stream whose ticket fails with 401 recovers once a fresh sign-in succeeds", async () => {
  let ticketStatus = 401;
  vi.stubGlobal("fetch", (url: string) => {
    const path = String(url);
    if (path.includes("stream-ticket")) {
      return Promise.resolve(
        new Response(
          JSON.stringify(ticketStatus === 200 ? { base: "https://edge.test", ticket: "t2" } : { detail: "not signed in" }),
          { status: ticketStatus },
        ),
      );
    }
    return Promise.resolve(new Response(JSON.stringify(path), { status: 200 }));
  });

  render(<Frame />);
  await act(() => vi.advanceTimersByTimeAsync(2500));
  expect(FakeStream.opened).toHaveLength(0);

  ticketStatus = 200;
  await act(() => vi.advanceTimersByTimeAsync(10_000));
  expect(FakeStream.opened).toHaveLength(1);
});
