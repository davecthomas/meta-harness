import { act, cleanup, render } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { read } from "../../client";
import { forget, useData } from "../../data";
import { goalChanged, useGoalChanged } from "./goalSync";
import { PLAN_CHANGED } from "./needActions";

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("fetch", (url: string) =>
    Promise.resolve(new Response(JSON.stringify(String(url).includes("stream-ticket") ? { base: "https://edge.test", ticket: "t1" } : { needs: [], tasks: [], goals: [], total: 0 }), { status: 200, headers: { "Content-Type": "application/json" } })));
});

afterEach(() => {
  cleanup();
  forget();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

function Part({ goalId, onChange }: { goalId: string; onChange: () => void }) {
  useGoalChanged(goalId, onChange);
  return null;
}
test("an action on a goal tells every part of its page, the plan and what needs the operator, at once", () => {
  const heard: string[] = [];
  window.addEventListener(PLAN_CHANGED, () => heard.push("plan"));
  render(<><Part goalId="g-1" onChange={() => heard.push("a")} /><Part goalId="g-1" onChange={() => heard.push("b")} /><Part goalId="g-2" onChange={() => heard.push("other")} /></>);
  act(() => goalChanged("g-1"));
  // Both parts of g-1's page in the same moment; another goal's page is left alone.
  expect(heard).toEqual(["a", "b", "plan"]);
});

test("an action on a goal tells the store, which reads what the goal's work touches and nothing of another goal", async () => {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(String(url));
    return Promise.resolve(new Response(JSON.stringify({ needs: [], tasks: [], goals: [], total: 0 }), { status: 200 }));
  });
  const spend = (goal: string) => read<unknown>(`/v1/goals/${goal}/spend`, { on: ["spend", "task", "goal"], goal });
  function Shows({ goal }: { goal: string }) {
    useData(spend(goal));
    return null;
  }
  render(<><Shows goal="g-1" /><Shows goal="g-2" /></>);
  await act(async () => vi.advanceTimersByTimeAsync(10));
  const before = asked.length;
  act(() => goalChanged("g-1"));
  await act(async () => vi.advanceTimersByTimeAsync(10));
  const after = asked.slice(before);
  expect(after).toContain("/v1/goals/g-1/spend");
  expect(after).not.toContain("/v1/goals/g-2/spend");
  expect(after).toContain("/v1/needs");
});
