// Created by the meta-harness in run t-470050facff9:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { act, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { RunningTimer, formatRunning } from "./RunningTimer";

type Fields = { id: string; status: string; running_seconds: number | null; running_since: string | null; running_as_of: string | null };
const base: Fields = { id: "g1", status: "active", running_seconds: 6128, running_since: "2026-01-01T00:00:00Z", running_as_of: "2026-01-01T00:01:00Z" };

function show(goal: Partial<Fields>) {
  return render(<MantineProvider theme={theme}><RunningTimer goal={{ ...base, ...goal }} /></MantineProvider>);
}
const text = () => screen.getByTestId("running-timer").textContent;

beforeEach(() => vi.useFakeTimers());
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

test("formats the time", () => {
  expect(formatRunning(6128)).toBe("1h 42m 08s");
  expect(formatRunning(65)).toBe("1m 05s");
  expect(formatRunning(11520, true)).toBe("3h 12m");
});

test("a running goal counts up each second", () => {
  show({});
  expect(text()).toBe("1h 42m 08s");
  act(() => { vi.advanceTimersByTime(3000); });
  expect(text()).toBe("1h 42m 11s");
});

test("a paused goal holds its total", () => {
  show({ status: "paused", running_since: null });
  act(() => { vi.advanceTimersByTime(5000); });
  expect(text()).toBe("1h 42m 08s");
});

test("a met goal shows Took", () => {
  show({ status: "met", running_seconds: 11520, running_since: null });
  expect(text()).toBe("Took 3h 12m");
});

test("a clock hours off shows the server's time", () => {
  vi.setSystemTime(new Date("2031-06-01T12:00:00Z"));
  show({});
  expect(text()).toBe("1h 42m 08s");
  act(() => { vi.advanceTimersByTime(2000); });
  expect(text()).toBe("1h 42m 10s");
});

test("a new figure from a live update replaces the count", () => {
  const view = show({});
  act(() => { vi.advanceTimersByTime(4000); });
  view.rerender(<MantineProvider theme={theme}><RunningTimer goal={{ ...base, running_seconds: 7200, running_as_of: "2026-01-01T00:02:00Z" }} /></MantineProvider>);
  expect(text()).toBe("2h 00m 00s");
});

test("no figure shows no timer", () => {
  show({ running_seconds: null, running_since: null });
  expect(screen.queryByTestId("running-timer")).toBeNull();
});

test("a screen reader gets a label, and the ticking text is not live", () => {
  const { container } = show({});
  expect(screen.getByRole("group", { name: "Time the goal has been running" })).toBeTruthy();
  expect(container.querySelector("[aria-live]")).toBeNull();
});

// The plan as the planner serves it for a goal being planned: drafting while it names a planning task.
function servePlan(plan: { planning_task_id: string | null; planning_asked_at: string }) {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    const body = url === "/v1/goals/g1/plan" ? { goal_id: "g1", status: "planning", plan: null, ...plan } : { detail: "not stubbed" };
    return Promise.resolve(new Response(JSON.stringify(body), { status: url === "/v1/goals/g1/plan" ? 200 : 404, headers: { "Content-Type": "application/json" } }));
  });
  return asked;
}

test("a goal being planned counts from when the planner was asked, from the plan the store holds", async () => {
  vi.setSystemTime(new Date("2026-11-22T10:01:05Z"));
  const asked = servePlan({ planning_task_id: "t-plan", planning_asked_at: "2026-11-22T10:00:00Z" });
  show({ status: "planning" });
  await waitFor(() => expect(screen.getByRole("group", { name: "Time the goal has been planning" }).textContent).toBe("1m 05s"));
  act(() => { vi.advanceTimersByTime(3000); });
  expect(text()).toBe("1m 08s");
  expect(asked).toEqual(["/v1/goals/g1/plan"]);
});

test("a drafted plan that waits for approval shows no planning count", async () => {
  vi.setSystemTime(new Date("2026-11-22T10:01:05Z"));
  const asked = servePlan({ planning_task_id: null, planning_asked_at: "2026-11-22T10:00:00Z" });
  show({ status: "planning" });
  await waitFor(() => expect(asked).toEqual(["/v1/goals/g1/plan"]));
  await act(async () => { await vi.advanceTimersByTimeAsync(100); });
  expect(screen.queryByRole("group", { name: "Time the goal has been planning" })).toBeNull();
  expect(screen.getByRole("group", { name: "Time the goal has been running" })).toBeTruthy();
});

test("a goal not being planned reads no plan", () => {
  const asked = servePlan({ planning_task_id: "t-plan", planning_asked_at: "2026-11-22T10:00:00Z" });
  show({});
  expect(asked).toEqual([]);
});

test("at phone width the timer may shrink and fixes no width", () => {
  show({});
  const el = screen.getByTestId("running-timer");
  expect(el.style.flex).toBe("0 1 auto");
  expect(el.style.width).toBe("");
});
