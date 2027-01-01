import { afterEach, expect, test, vi } from "vitest";
import type { Goal, Task } from "../../api";
import { retries } from "../../client";
import { changed, streamIs } from "../../data";
import { aboutGoal, forgetNeeds, needsOfGoal, needsYouItems, needsYouNote, useNeedsYou, type ServerNeed } from "./needsYou";
import { forgetRepoHealth } from "../repos/health";
import { raisesGoalBudget } from "../goals/needActions";

afterEach(() => {
  vi.unstubAllGlobals();
  forgetNeeds();
  retries.baseMs = 400;
});

function need(more: Partial<ServerNeed>): ServerNeed {
  return { key: "k", what: "Why it waits.", ref: "", action: "open_task", task_id: "", pr_url: "", asks: "Open the task", title: "", since: "", goal_id: "", goal: "", label: "", ...more };
}

test("a row is what the planner's list says: what it asks, what it is about, why, and where to go", () => {
  const rows = needsYouItems([
    need({ key: "approve_plan:g-1", action: "approve_plan", asks: "Approve the plan", goal_id: "g-1", goal: "Add exports", what: "The plan is ready, with 3 new tasks. None of its tasks start until you approve it." }),
    need({ key: "merge:t-1", action: "merge", asks: "Merge", task_id: "t-1", title: "CSV export", goal_id: "g-1", goal: "Add exports", pr_url: "https://github.com/o/r/pull/9", what: "CSV export: its pull request passed checks and review.", since: "2026-11-23T10:00:00Z" }),
    need({ key: "raise_budget:g-2", action: "raise_budget", asks: "Raise the budget", goal_id: "g-2", goal: "Add imports" }),
    need({ key: "replace_model:engine:old", action: "replace_model", asks: "Replace the model", title: "engine:old" }),
  ]);

  expect(rows.map((r) => [r.key, r.action, r.title, r.to])).toEqual([
    ["approve_plan:g-1", "Approve the plan", "Add exports", "/goals/g-1?need=approve_plan&key=approve_plan%3Ag-1"],
    ["task-t-1", "Merge", "CSV export", "/tasks/t-1"],
    ["goal-g-2", "Raise the budget", "Add imports", "/goals/g-2?need=raise_budget&key=raise_budget%3Ag-2"],
    ["replace_model:engine:old", "Replace the model", "engine:old", "/config?kind=ai_models#models-to-replace"],
  ]);
  expect(rows[0].detail).toBe("The plan is ready, with 3 new tasks. None of its tasks start until you approve it.");
  expect([rows[1].href, rows[1].hrefLabel, rows[1].since]).toEqual(["https://github.com/o/r/pull/9", "Open the pull request", "2026-11-23T10:00:00Z"]);
  expect(rows[0].href).toBeUndefined();
});

test("a need about no goal opens the page that shows what it is about, never the list of goals", () => {
  const to = (action: string, more: Partial<ServerNeed> = {}) => needsYouItems([need({ action: action as ServerNeed["action"], ...more })])[0].to;
  const card = "/sysadmin/health?q=planner%3Asweep+a1&view=all";
  expect([to("send_to_self_healing", { signature: "planner:sweep a1" }), to("file_health_issue", { signature: "planner:sweep a1" })]).toEqual([card, card]);
  expect(to("check_health", { signature: "health:high" })).toBe("/sysadmin/health");
  expect([to("fix_setting"), to("check_events", { search: "could not read" })]).toEqual(["/sysadmin/logs", "/sysadmin/logs?minutes=1440&q=could%20not%20read"]);
  expect([to("choose_pickup"), to("move_filed_issue", { ref: "github:o/r#7" })]).toEqual(["/config?kind=trackers", "/config?kind=trackers"]);
  expect(to("send_invite", { email: "pat@example.com" })).toBe("/sysadmin/users?invite=pat%40example.com");
  expect([to("servers_due", { add: 2 }), to("servers_limit"), to("servers_failed")]).toEqual(["/sysadmin/scale", "/sysadmin/scale", "/sysadmin/scale"]);
  // A kind a newer planner serves.
  expect(to("later_action")).toBe("/");
  // The same kind about a goal opens that goal at the need.
  expect(to("choose_pickup", { goal_id: "g-1" })).toBe("/goals/g-1?need=choose_pickup&key=k");
});

test("a watching goal's month budget need keys and links as a goal's budget need does", () => {
  const [row] = needsYouItems([need({ key: "raise_or_stop_watching:g-3", action: "raise_or_stop_watching", asks: "Raise the budget or stop watching", goal_id: "g-3", goal: "Issues labeled mh:fix" })]);
  expect([row.key, row.action, row.title, row.to]).toEqual(["goal-g-3", "Raise the budget or stop watching", "Issues labeled mh:fix", "/goals/g-3?need=raise_or_stop_watching&key=raise_or_stop_watching%3Ag-3"]);
  expect(raisesGoalBudget("raise_or_stop_watching")).toBe(true);
  expect(raisesGoalBudget("raise_budget")).toBe(true);
  expect(raisesGoalBudget("open_task")).toBe(false);
});

test("the console decides nothing: a task or goal read beside the list only adds to what a row draws", () => {
  const failed = { id: "t-2", title: "Import", status: "failed", status_reason: "the run reached its turn limit", external_ref: "mh:i-2" } as unknown as Task;
  const running = { id: "t-9", title: "Search", status: "failed", status_reason: "x" } as unknown as Task;
  const goal = { id: "g-1", statement: "Add exports", status: "planning" } as unknown as Goal;

  // Tasks and goals with no need in the list make no row, whatever their status.
  expect(needsYouItems([], [failed, running], [goal])).toEqual([]);
  const [row] = needsYouItems([need({ key: "retry:t-2", action: "retry", asks: "Retry or fix", task_id: "t-2", title: "Import", what: "Import failed." })], [failed, running], [goal]);
  expect([row.key, row.action, row.task?.id]).toEqual(["task-t-2", "Retry or fix", "t-2"]);
  // A need whose task could not be read is still a row.
  const [bare] = needsYouItems([need({ key: "retry:t-3", action: "retry", asks: "Retry or fix", task_id: "t-3", title: "Export", what: "Export failed." })]);
  expect([bare.title, bare.detail, bare.task]).toEqual(["Export", "Export failed.", undefined]);
});

test("a need several goals share is about each of them, and any other need is about its own goal", () => {
  // The one GitHub permission need of goals that act as one connection keeps the first goal's id (planner/needs.py).
  const shared = need({ key: "grant_github:s", action: "grant_github", goal_id: "g-1", goal_ids: ["g-1", "g-2"] });
  const own = need({ key: "retry:t-1", action: "retry", task_id: "t-1", goal_id: "g-1" });
  expect([aboutGoal(shared, "g-2"), aboutGoal(own, "g-2"), aboutGoal(own, "g-1")]).toEqual([true, false, true]);
  expect(needsOfGoal(needsYouItems([shared, own]), "g-2").map((n) => n.key)).toEqual(["grant_github:s"]);
  expect(needsOfGoal(null, "g-1")).toEqual([]);
});

test("the count's note says what it is made of", () => {
  expect(needsYouNote(null)).toBe("");
  expect(needsYouNote([])).toBe("All good here.");
  const rows = needsYouItems([need({ key: "a", asks: "Merge" }), need({ key: "b", asks: "Merge" }), need({ key: "c", asks: "Approve the plan" })]);
  expect(needsYouNote(rows)).toBe("2 to merge, 1 to approve the plan.");
});

test("every page shares one read of the list, and a read that fails keeps the list it had", async () => {
  const asked: string[] = [];
  let fail = false;
  retries.baseMs = 0;
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    const body = url.startsWith("/v1/needs") ? { needs: [need({ key: "approve_plan:g-1", action: "approve_plan", asks: "Approve the plan", goal_id: "g-1", goal: "Add exports" })], count: 1 } : { tasks: [], goals: [], total: 0 };
    return Promise.resolve(new Response(JSON.stringify(fail && url.startsWith("/v1/needs") ? { detail: "the planner is restarting" } : body), { status: fail && url.startsWith("/v1/needs") ? 503 : 200, headers: { "Content-Type": "application/json" } }));
  });

  const seen: { page: string; items: string[] | null; error: string | null }[] = [];
  const Probe = ({ page }: { page: string }) => {
    const { items, error } = useNeedsYou();
    seen.push({ page, items: items && items.map((i) => i.title), error });
    return null;
  };
  const { act, render, waitFor } = await import("@testing-library/react");
  const { createElement, Fragment } = await import("react");
  render(createElement(Fragment, null, createElement(Probe, { page: "a" }), createElement(Probe, { page: "b" })));
  const last = (page: string) => seen.filter((s) => s.page === page).at(-1);
  await waitFor(() => expect([last("a")?.items, last("b")?.items]).toEqual([["Add exports"], ["Add exports"]]));
  // Two pages showing the list make one read.
  expect(asked.filter((u) => u.startsWith("/v1/needs"))).toHaveLength(1);

  // A change to the needs reads the list again, for both pages. This read fails: both keep the list and say why.
  fail = true;
  await act(() => changed({ kinds: ["needs"] }));
  expect(asked.filter((u) => u.startsWith("/v1/needs")).length).toBeGreaterThan(1);
  await waitFor(() => expect(last("a")?.error).toBe("the planner is restarting"));
  expect([last("a")?.items, last("b")?.items, last("b")?.error]).toEqual([["Add exports"], ["Add exports"], "the planner is restarting"]);
});

test("a read of the list that got no answer hands on what its error said, for Details", async () => {
  vi.stubGlobal("fetch", (url: string) =>
    url.startsWith("/v1/needs")
      ? Promise.reject(new TypeError("socket hang up"))
      : Promise.resolve(new Response(JSON.stringify({ tasks: [], goals: [], total: 0 }), { status: 200, headers: { "Content-Type": "application/json" } })),
  );
  let seen: { error: string | null; more?: string } | null = null;
  const Probe = () => {
    const { error, more } = useNeedsYou();
    seen = { error, more };
    return null;
  };
  const { render, waitFor } = await import("@testing-library/react");
  const { createElement } = await import("react");
  render(createElement(Probe));
  await waitFor(() => expect(seen).toEqual({ error: "Muxxy could not be reached. Try again.", more: "socket hang up" }));
});

test("with the stream up and nothing changing, the list is read once in an hour", async () => {
  // Every change to the list is an event that names the needs or the configuration, so it has no pace.
  vi.useFakeTimers();
  try {
    const asked: string[] = [];
    vi.stubGlobal("fetch", (url: string) => {
      asked.push(url);
      const body = url.startsWith("/v1/needs") ? { needs: [], count: 0 } : { tasks: [], goals: [], total: 0 };
      return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
    });
    const Probe = () => {
      useNeedsYou();
      return null;
    };
    const { act, render } = await import("@testing-library/react");
    const { createElement } = await import("react");
    act(() => streamIs(true));
    render(createElement(Probe));
    await act(() => vi.advanceTimersByTimeAsync(10));
    await act(() => vi.advanceTimersByTimeAsync(60 * 60 * 1000));
    const reads = () => asked.filter((u) => u.startsWith("/v1/needs")).length;
    expect(reads()).toBe(1);
    // A save of System health's settings is a change of configuration, which its needs read.
    await act(() => changed({ kinds: ["config"] }));
    expect(reads()).toBe(2);
  } finally {
    vi.useRealTimers();
  }
});

test("a need is marked as waiting on an outside system only by the planner's own field", () => {
  // The task's words name an outage, yet nothing served says a system holds it: the words decide nothing.
  const mine = { id: "t-2", status: "failed", status_reason: "GitHub Actions is having an outage", standing: { owner: "operator" } } as unknown as Task;
  const rows = needsYouItems([need({ key: "a", action: "retry", task_id: "t-1", held_by: "github_actions" }), need({ key: "b", action: "retry", task_id: "t-2" })], [mine], []);
  expect(rows.map((r) => r.system)).toEqual(["github_actions", undefined]);
});

test("the list keeps what an outside system holds apart: it is not counted, and is not lost", async () => {
  const answer = (body: unknown) => Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  vi.stubGlobal("fetch", (url: string) => {
    // The planner serves the two lists apart: the console only draws them.
    if (url === "/v1/needs") return answer({ needs: [need({ key: "b", action: "merge", task_id: "t-2", title: "Yours" })], waiting: [need({ key: "waiting:a", action: "open_task", task_id: "t-1", title: "Held", held_by: "github_actions" })] });
    if (url.startsWith("/v1/tasks")) return answer({ tasks: [{ id: "t-2", status: "ready", standing: { owner: "operator" } }], total: 1 });
    if (url.startsWith("/v1/repos/health")) return answer({ repos: [], failing: 0 });
    return answer({ goals: [], total: 0 });
  });
  const seen: { items: string[]; waiting: string[] }[] = [];
  const Probe = () => {
    const { items, waiting } = useNeedsYou();
    if (items) seen.push({ items: items.map((i) => i.title), waiting: waiting.map((w) => w.title) });
    return null;
  };
  const { render, waitFor } = await import("@testing-library/react");
  const { createElement } = await import("react");
  forgetRepoHealth();
  render(createElement(Probe));
  await waitFor(() => expect(seen.at(-1)).toEqual({ items: ["Yours"], waiting: ["Held"] }));
});
