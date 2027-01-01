import type { ReactElement } from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { changed, readNow, READS_AGAIN } from "../../data";
import { CHECK_FIRST, NOTHING_CHANGED } from "../../action";
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { GoalPage } from "./GoalPage";
import { GoalsPage } from "./GoalsPage";
import { issueAddress } from "./issueAddress";
import { KEPT_TABS } from "./lastTab";
import { proseOnce } from "./proseOnce";
import { theme } from "../../theme";
import { fakeTime, pass } from "../../testClock";
import { setTrackers } from "../trackers/refs";
import type { Trackers } from "../trackers/api";
import { forgetNeeds, needsYouItems, type ServerNeed } from "../overview/needsYou";
import { api, type IssueProgress } from "../../api";
import { NeedButton } from "./needActions";

function respond(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
}

afterEach(() => {
  vi.unstubAllGlobals();
  setTrackers(null);
  // The list of what needs the operator is one copy for the console: one test's is not the next one's.
  forgetNeeds();
  // The tab each goal was left on is kept in the browser: one test's is not the next one's.
  localStorage.clear();
});

// The moves the planner serves for a goal in each status (planner/goal_moves.py, tests/planner/test_goal_moves.py).
const SERVED_MOVES: Record<string, string[]> = {
  not_started: ["start", "cancel", "change", "follow_up"],
  active: ["sweep", "pause", "cancel", "change", "follow_up"],
  paused: ["resume", "cancel", "change", "follow_up"],
  stalled: ["resume", "cancel", "change", "follow_up"],
  planning: ["cancel", "change", "follow_up"],
  budget_exhausted: ["cancel", "change", "follow_up"],
  met: ["reopen", "follow_up"],
  canceled: ["reopen", "follow_up", "delete"],
};
// What the planner serves with a goal: its moves, and whether it is over or being planned.
function servedGoal<T extends { status: string; started_at?: string | null }>(goal: T) {
  const key = goal.status === "paused" && !goal.started_at ? "not_started" : goal.status;
  return { ...goal, moves: SERVED_MOVES[key] ?? [], ended: ["met", "canceled"].includes(goal.status), planning: goal.status === "planning" };
}

const SAVED = {
  id: "g-1",
  statement: "Fix the save bugs",
  repos: ["o/a"],
  label: "bug",
  modality: "fix",
  status: "paused",
  auto_merge: false,
  max_usd: null,
  priority: 0,
  created_by: "dave",
  created_at: "2026-11-08T20:40:00Z",
  started_at: null,
};

function renderAt(path: string, element: ReactElement) {
  return render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/goals" element={element} />
          <Route path="/goals/:goalId" element={element} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
}

// The planner's own answers for one task held by GitHub Actions during trouble short of an outage.
test("a goal that stands still in partial trouble says that it waits, and never that Muxxy keeps working", async () => {
  const trouble = { id: "github_actions", name: "GitHub Actions", since: "2026-12-30T20:00:00Z", says: "", held: 1 };
  const about = (system: string, says: string) => ({ key: `outside_trouble:${system}`, kind: "outside_trouble", tone: "info", says, since: null, url: null, label: null, system, affects: { everything: false, tasks: ["t-1"], goals: ["g-1"], repos: [] } });
  const standing = { state: "outside", reason: "GitHub Actions is having trouble, so this waits.", ask: "", moving: 0, outside: "github_actions", need: null };
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/goals/g-1") return respond(servedGoal({ ...SAVED, status: "active", started_at: "2026-11-08T20:45:00Z", standing, issues: [] }));
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    if (url === "/v1/outside") return respond({ down: [], trouble: [trouble] });
    if (url === "/v1/conditions") return respond({ conditions: [
      about("github_actions", "GitHub Actions is having trouble, so some checks may be late. Muxxy keeps working."),
      about("github_pulls", "GitHub's pull requests service is having trouble, so pull requests and merges may be slow. Muxxy keeps working."),
    ] });
    return respond({ detail: "not stubbed" }, 404);
  });
  renderAt("/goals/g-1", <GoalPage />);

  // Another system's notice still shows: nothing else on the page says it.
  expect((await screen.findByTestId("condition")).getAttribute("data-condition")).toBe("outside_trouble:github_pulls");
  await waitFor(() => expect(screen.getByTestId("goal-waits-outside").textContent).toBe("Waiting on GitHub Actions. Nothing needed from you."));
  expect(screen.queryByText(/some checks may be late/)).toBeNull();
});

test("a health event does not read a goal's row again", () => {
  // Most health events name no goal, so each would read every goal in view again.
  expect(api.goal("g-1").about.on).not.toContain("health");
});

test("the problem a goal fixes is read with the goal: a change to the goal reads it again, and no timer or health event does", async () => {
  fakeTime();
  const problem = { service: "planner", kind: "defect", message: "A write failed.", week_count: 3, last_seen: SAVED.created_at };
  const reads = vi.fn()
    .mockReturnValueOnce({ ...problem, freshness: "active", priority: "high" })
    .mockReturnValue({ ...problem, freshness: "expired", priority: null });
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/goals/g-1") return respond(servedGoal({ ...SAVED, status: "active", started_at: SAVED.created_at, issues: [], health_problem: reads() }));
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    return respond({ detail: "not stubbed" }, 404);
  });
  renderAt("/goals/g-1", <GoalPage />);
  const card = await screen.findByTestId("goal-health-problem");
  await pass(60 * 60_000);
  await act(() => changed({ kinds: ["health", "needs"] }));
  expect(card.textContent).toContain("High priority defect");
  expect(reads).toHaveBeenCalledTimes(1);
  await act(() => changed({ kinds: ["goal"], goal: "g-1" }));
  expect(card.textContent).toContain("Expired");
  expect(reads).toHaveBeenCalledTimes(2);
});

test("a saved goal shows Not started with its label's open issues, and Start resumes it", async () => {
  const posted: string[] = [];
  let goal: Record<string, unknown> = SAVED;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method === "POST") {
      posted.push(url);
      goal = { ...SAVED, status: "active", started_at: "2026-11-08T20:45:00Z" };
      return respond(servedGoal(goal as typeof SAVED));
    }
    if (url === "/v1/goals/g-1") return respond(servedGoal({ ...(goal as typeof SAVED), issues: [] }));
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    if (url === "/v1/repos/o/a/issues?label=bug&tracker=github")
      return respond({
        issues: [
          { ref: "github:o/a#1", number: 1, title: "Crash on save", labels: ["bug"], updated_at: "2026-11-08T20:00:00Z", held_by: null },
        ],
      });
    return respond({ detail: "not stubbed" }, 404);
  });

  renderAt("/goals/g-1", <GoalPage />);

  // A goal not started opens on Overview: its label's waiting issues are in the Work tab.
  fireEvent.click(await screen.findByRole("tab", { name: "Work" }));
  expect(await screen.findByText("Crash on save")).toBeTruthy();
  expect(screen.getAllByText("Not started").length).toBeGreaterThan(0);
  expect(screen.queryByRole("button", { name: "Resume" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Start" }));

  await waitFor(() => expect(posted).toEqual(["/v1/goals/g-1/resume"]));
  expect(await screen.findByRole("button", { name: "Pause" })).toBeTruthy();
  expect(screen.queryByText("Crash on save")).toBeNull();
});

test("the Goals list tells a goal not started from one paused after running", async () => {
  vi.stubGlobal("fetch", () =>
    respond({
      goals: [SAVED, { ...SAVED, id: "g-2", statement: "Paused one", started_at: "2026-11-08T20:45:00Z" }],
      total: 2,
    }),
  );

  renderAt("/goals", <GoalsPage />);

  const table = within(await screen.findByTestId("rows-table"));
  expect(table.getByText("Not started")).toBeTruthy();
  expect(table.getByText("Paused")).toBeTruthy();
});

function goal(status: string) {
  return servedGoal({
    id: "g-1",
    title: "Crash fixes",
    statement: "Fix issue #55",
    repos: ["o/r"],
    label: "mh:fix",
    modality: "fix",
    status,
    auto_merge: false,
    max_usd: null,
    priority: 0,
    created_by: "dave",
    created_at: "2026-11-08T20:40:00Z",
    // Started: these goals ran before they reached this status.
    started_at: "2026-11-08T20:41:00Z",
    closed_at: ["met", "canceled"].includes(status) ? "2026-11-09T10:00:00Z" : null,
    issues: [],
  });
}

// The goal page over a fake API: GET returns the goal in `status`, and a POST action moves it to `after`.
function renderGoal(status: string, after: Record<string, string> = {}) {
  const posted: string[] = [];
  let current = status;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method === "POST") {
      const action = url.split("/").pop() ?? "";
      posted.push(action);
      current = after[action] ?? current;
      return respond(goal(current));
    }
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    return respond(goal(current));
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/goals/g-1"]}>
        <Routes>
          <Route path="/goals/:goalId" element={<GoalPage />} />
          <Route path="/goals/:goalId/change" element={<p>Change page</p>} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
  return posted;
}

test("Change goal opens the goal's change page, with no dialog", async () => {
  renderGoal("active");
  fireEvent.click(await screen.findByRole("button", { name: "Change goal" }));
  expect(await screen.findByText("Change page")).toBeTruthy();
  expect(screen.queryByRole("dialog")).toBeNull();
});

// A goal completes by itself, once its issues are closed and none of its tasks has work left. Nobody marks it
// complete by hand: stopping its work is Cancel goal, and holding it is Pause.
test.each(["active", "paused", "stalled", "budget_exhausted"])("a %s goal can be canceled, never completed by hand or reopened", async (status) => {
  renderGoal(status);
  expect(await screen.findByRole("button", { name: "Cancel goal" })).toBeTruthy();
  proseOnce(screen.getByRole("tabpanel"));
  expect(screen.queryByRole("button", { name: "Complete goal" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Reopen goal" })).toBeNull();
});

test.each(["met", "canceled"])("a %s goal can be reopened, not canceled", async (status) => {
  renderGoal(status);
  expect(await screen.findByRole("button", { name: "Reopen goal" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Complete goal" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Cancel goal" })).toBeNull();
});

test("Reopen goal makes a met goal active again", async () => {
  const posted = renderGoal("met", { reopen: "active" });
  const button = await screen.findByRole("button", { name: "Reopen goal" });
  fireEvent.click(button);
  // Busy from the press, in the same frame, until the store has read the goal again and the page shows it.
  expect(button.textContent).toBe("Reopening…");
  await waitFor(() => expect(posted).toEqual(["reopen"]));
  expect(await screen.findByRole("button", { name: "Cancel goal" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: /Reopen/ })).toBeNull();
});

test("a goal move that is refused says why and what to do, and the button is given back", async () => {
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method === "POST") return Promise.resolve(new Response(JSON.stringify({ detail: "The goal's repo is gone. Add a repo first" }), { status: 409, headers: { "Content-Type": "application/json" } }));
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    return respond(goal("met"));
  });
  renderAt("/goals/g-1", <GoalPage />);
  const button = await screen.findByRole("button", { name: "Reopen goal" });
  fireEvent.click(button);
  expect(button.textContent).toBe("Reopening…");
  // The reason shows beside the button that was pressed, from the button's own action, and not in a page alert.
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain("The goal's repo is gone. Add a repo first");
  expect(failed.textContent).toContain(NOTHING_CHANGED);
  expect(failed.parentElement?.contains(screen.getByRole("button", { name: "Reopen goal" }))).toBe(true);
  expect(screen.queryByTestId("error-alert")).toBeNull();
  await waitFor(() => expect(screen.getByRole("button", { name: "Reopen goal" }).hasAttribute("disabled")).toBe(false));
});

test("a goal move with no answer says to check the page before trying again, and never to reload", async () => {
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method === "POST") return Promise.resolve(new Response(JSON.stringify({ detail: "The planner did not answer in time." }), { status: 502, headers: { "Content-Type": "application/json" } }));
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    return respond(goal("active"));
  });
  renderAt("/goals/g-1", <GoalPage />);
  fireEvent.click(await screen.findByRole("button", { name: "Pause" }));
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain(CHECK_FIRST);
  expect(failed.textContent).not.toContain("Reload");
  expect(screen.queryByTestId("error-alert")).toBeNull();
});

test("a cancel that could not close every issue says which while the goal stays canceled", async () => {
  let current = goal("active");
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method === "POST" && url.endsWith("/cancel")) {
      current = goal("canceled");
      return respond({ issues: { closed: [], errors: ["VL-9: Jira refused the change"] } });
    }
    if (init?.method === "POST" && url.endsWith("/reopen")) {
      current = goal("active");
      return respond(current);
    }
    if (url.endsWith("/cancel-effects")) return respond({ goal_id: "g-1", canceled: [], stopped: [], left: [] });
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    return respond(current);
  });
  renderAt("/goals/g-1", <GoalPage />);
  fireEvent.click(await screen.findByRole("button", { name: "Cancel goal" }));
  await screen.findByTestId("cancel-goal");
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel goal" }));
  const alert = await screen.findByTestId("error-alert");
  expect(alert.textContent).toContain("The goal is canceled, and one of its issues could not be closed: VL-9: Jira refused the change. Close it in GitHub.");
  // A reload closes no issue, so the alert offers none.
  expect(within(alert).queryByRole("button", { name: "Reload to try again" })).toBeNull();
  // Once the goal is reopened, the note is gone.
  fireEvent.click(await screen.findByRole("button", { name: "Reopen goal" }));
  await waitFor(() => expect(screen.queryByTestId("error-alert")).toBeNull());
});

test("a goal whose refresh failed says the page tries again, and keeps what it shows", async () => {
  let fail = false;
  vi.stubGlobal("fetch", (url: string) => {
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    if (fail && url === "/v1/goals/g-1") return Promise.resolve(new Response(JSON.stringify({ detail: "The planner is restarting." }), { status: 503, headers: { "Content-Type": "application/json" } }));
    return respond(goal("active"));
  });
  renderAt("/goals/g-1", <GoalPage />);
  await screen.findByRole("button", { name: "Pause" });
  fail = true;
  await act(() => changed({ kinds: ["goal"], goal: "g-1" }));
  const alert = await screen.findByTestId("error-alert");
  expect(alert.textContent).toContain("The goal could not be refreshed: The planner is restarting.");
  expect(alert.textContent).toContain(READS_AGAIN);
  expect(screen.getByRole("button", { name: "Pause" })).toBeTruthy();
});

test("a row with a task opens the task, and its links open GitHub instead", async () => {
  const running = { ...goal("active"), started_at: "2026-11-08T20:41:00Z", issues: [
    { ref: "github:o/r#7", repo: "o/r", task_id: "t-7", state: "open", depends_on: [], refused_reason: null },
    { ref: "github:o/r#8", repo: "o/r", task_id: null, state: "open", depends_on: [], refused_reason: "no checks" },
  ] };
  const task = { id: "t-7", external_ref: "github:o/r#7", repo: "o/r", task_type: "bug", title: "Fix the crash", status: "running",
    status_reason: null, cancel_requested: false, goal_id: "g-1", pr_url: "https://github.com/o/r/pull/9", acceptance_checks: [],
    created_at: "2026-11-08T20:41:00Z", updated_at: "2026-11-08T20:42:00Z" };
  vi.stubGlobal("fetch", (url: string) => {
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [task], total: 1 });
    // The board's spend is the goal's Spend read: each task's cost and the total, from one place.
    if (url.endsWith("/spend")) return respond({ goal_id: "g-1", max_usd: null, usd: "1.25", by_kind: {}, tasks: [{ task_id: "t-7", title: "Fix the crash", status: "running", usd: "1.25", by_kind: {}, runs: 1, turns: 3 }] });
    return respond(running);
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/goals/g-1"]}>
        <Routes>
          <Route path="/goals/:goalId" element={<GoalPage />} />
          <Route path="/tasks/:taskId" element={<p>task page</p>} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );

  expect((await screen.findAllByText("Fix the crash")).length).toBeGreaterThan(0);
  // An active goal opens on its board, whose cards show what the goal's Spend read says each task cost.
  expect((await screen.findAllByText("$1.25")).length).toBeGreaterThan(0);
  fireEvent.click(screen.getByText("Table"));
  expect((await screen.findByTestId("issue-row-github:o/r#8")).getAttribute("role")).toBeNull();
  fireEvent.click(screen.getAllByText("#9")[0]);
  expect(screen.queryByText("task page")).toBeNull();

  fireEvent.keyDown(screen.getByRole("link", { name: "Open task Fix the crash" }), { key: "Enter" });

  expect(await screen.findByText("task page")).toBeTruthy();
});

// A planning task belongs to no issue, and the goal's Spend read counts it: a goal that only planned, or was
// canceled while it planned, showed $0.00 after its paid planning runs.
test.each(["planning", "canceled"])("a %s goal whose only task planned shows what that task spent", async (status) => {
  const planner = { id: "t-plan", external_ref: "goal:g-1:plan", repo: "o/r", task_type: "plan", title: "Plan the goal", status: status === "planning" ? "running" : "canceled",
    status_reason: null, cancel_requested: false, goal_id: "g-1", pr_url: null, acceptance_checks: [], created_at: "2026-11-08T20:41:00Z", updated_at: "2026-11-08T20:42:00Z" };
  vi.stubGlobal("fetch", (url: string) => {
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [planner], total: 1 });
    if (url.endsWith("/spend")) return respond({ goal_id: "g-1", max_usd: null, usd: "2.50", by_kind: {}, tasks: [{ task_id: "t-plan", title: "Plan the goal", status: planner.status, usd: "2.50", by_kind: {}, runs: 1, turns: 9 }] });
    if (url.endsWith("/issues")) return respond({ issues: [] });
    if (url.endsWith("/plan")) return respond({ goal_id: "g-1", plan: null, approved_at: null, decision: { state: "none", says: "", buttons: [], planning: status === "planning" } });
    return respond(goal(status));
  });
  renderAt("/goals/g-1?tab=spend", <GoalPage />);
  await waitFor(() => expect(screen.getByTestId("goal-budget-line").textContent).toBe("$2.50 spent, no budget"));
});

test("the table says what a split issue became and what a new issue came from, and titles an issue with no task", async () => {
  const row = (n: number, more = {}) => ({
    ref: `github:o/r#${n}`, title: `Issue ${n}`, repo: "o/r", task_id: null, task_status: null, task_status_reason: null, state: "closed",
    depends_on: [], refused_reason: null, pr_url: null, pr_state: null, checks: null, ...more,
  });
  const issues = [
    row(1, { split_into: ["github:o/r#11", "github:o/r#12"], was_split: true, replaced: true, split_for_size: true, split_why: "It spans two services." }),
    row(2, { split_into: ["github:o/r#12"], was_split: true, replaced: true, split_for_size: false, split_why: "It repeats issue 1" }),
    row(12), row(5),
  ];
  vi.stubGlobal("fetch", (url: string) => (url.endsWith("/issues") ? respond({ issues }) : respond({ ...goal("met"), issues })));
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/goals/g-1"]}>
        <Routes>
          <Route path="/goals/:goalId" element={<GoalPage />} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
  // A met goal opens on Overview: its table is in the Work tab.
  fireEvent.click(await screen.findByRole("tab", { name: "Work" }));
  const of = async (n: number) => within(await screen.findByTestId(`issue-row-github:o/r#${n}`));
  const first = await of(1);
  expect((await first.findByTestId("split-note")).textContent).toBe("Too large for one task. Split into o/r#11 and o/r#12 · Why");
  expect(first.getByText("Issue 1")).toBeTruthy();
  expect(first.queryByText("No task")).toBeNull();
  expect(first.getByRole("link", { name: "o/r#12" }).getAttribute("href")).toBe("https://github.com/o/r/issues/12");
  const second = await of(2);
  expect(second.getByTestId("split-note").textContent).toBe("Split into o/r#12 · Why");
  fireEvent.click(second.getByRole("button", { name: "Why" }));
  expect(second.getByText("It repeats issue 1")).toBeTruthy();
  expect((await of(12)).getByTestId("split-note").textContent).toBe("Split from o/r#1 and o/r#2");
  const plain = await of(5);
  expect(plain.getByText("Issue 5")).toBeTruthy();
  expect(plain.getByText("No task")).toBeTruthy();
  expect(plain.queryByTestId("split-note")).toBeNull();
});

test("each issue a row waits on is a link to it in its tracker, and opens there, not the task", async () => {
  setTrackers({ trackers: [{ scheme: "jira", title: "Jira", issue_url_prefix: "https://example.atlassian.net/browse/" }] } as unknown as Trackers);
  const running = { ...goal("active"), started_at: "2026-11-08T20:41:00Z", issues: [
    { ref: "jira:VL-12", repo: "o/r", task_id: "t-7", state: "open", depends_on: ["jira:VL-10", "github:o/r#4", "mh:i-0123456789ab"], refused_reason: null },
  ] };
  const task = { id: "t-7", external_ref: "jira:VL-12", repo: "o/r", task_type: "bug", title: "Fix the crash", status: "queued",
    status_reason: null, cancel_requested: false, goal_id: "g-1", pr_url: null, acceptance_checks: [],
    created_at: "2026-11-08T20:41:00Z", updated_at: "2026-11-08T20:42:00Z" };
  vi.stubGlobal("fetch", (url: string) => (url.startsWith("/v1/tasks") ? respond({ tasks: [task], total: 1 }) : respond(running)));
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/goals/g-1"]}>
        <Routes>
          <Route path="/goals/:goalId" element={<GoalPage />} />
          <Route path="/tasks/:taskId" element={<p>task page</p>} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
  expect(await screen.findByText("Fix the crash")).toBeTruthy();
  fireEvent.click(screen.getByText("Table"));

  const waits = within(await screen.findByTestId("waits-on"));
  expect(waits.getByRole("link", { name: "VL-10" }).getAttribute("href")).toBe("https://example.atlassian.net/browse/VL-10");
  expect(waits.getByRole("link", { name: "o/r#4" }).getAttribute("href")).toBe("https://github.com/o/r/issues/4");
  // A task kept here has no page in any tracker: it stays text.
  expect(waits.getByText("Muxxy task · 6789ab").tagName).not.toBe("A");
  fireEvent.click(waits.getByRole("link", { name: "VL-10" }));
  expect(screen.queryByText("task page")).toBeNull();
  setTrackers(null);
});

test("a goal shows its title over its description, and its title is edited in place", async () => {
  let current = { ...goal("active"), started_at: "2026-11-08T20:41:00Z", title: "Fix issue 55", statement: "Close #55: the save loses the last edit.", max_usd: "10" };
  const patched: unknown[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method === "PATCH") {
      const body = JSON.parse(String(init.body));
      patched.push(body);
      current = { ...current, ...body };
      return respond(current);
    }
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    return respond(current);
  });
  renderAt("/goals/g-1", <GoalPage />);

  expect(await screen.findByRole("heading", { name: "Fix issue 55" })).toBeTruthy();
  expect(screen.getByText("Close #55: the save loses the last edit.")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Edit goal" })).toBeNull();
  expect(screen.getByRole("link", { name: "Change description" }).getAttribute("href")).toBe("/goals/g-1/change?step=4");
  fireEvent.click(screen.getByText("Fix issue 55"));
  const input = await screen.findByLabelText("Title");
  fireEvent.change(input, { target: { value: "Save keeps every edit" } });
  fireEvent.keyDown(input, { key: "Enter" });

  await waitFor(() => expect(patched).toEqual([{ title: "Save keeps every edit" }]));
  expect(await screen.findByRole("heading", { name: "Save keeps every edit" })).toBeTruthy();
});

test("the Goals list shows each goal's title, or the start of its description when it has none", async () => {
  vi.stubGlobal("fetch", () =>
    respond({
      goals: [
        { ...SAVED, title: "Save bugs" },
        { ...SAVED, id: "g-2", title: null, statement: "A description long enough that a list shows only its start, cut short to keep every row on one line." },
      ],
      total: 2,
    }),
  );

  renderAt("/goals", <GoalsPage />);

  const table = within(await screen.findByTestId("rows-table"));
  expect(table.getByText("Save bugs")).toBeTruthy();
  expect(table.getByText(/^A description long enough .*…$/)).toBeTruthy();
});

test("the board follows the stream of changes: a card with no task shows its issue's title, then moves once its task runs", async () => {
  vi.stubGlobal("EventSource", class { static CLOSED = 2; addEventListener() {} close() {} });
  const active = servedGoal({ ...SAVED, status: "active", started_at: "2026-11-08T20:45:00Z" });
  const link = { ref: "github:o/a#1", repo: "o/a", state: "open", depends_on: [], refused_reason: null, picked: false };
  const bare = { ...link, title: "Crash on save", task_id: null, task_status: null, task_status_reason: null, pr_url: null, pr_state: null, checks: null, column: "queued" };
  let started = false;
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    if (url === "/v1/goals/g-1") return respond({ ...active, issues: [{ ...link, task_id: started ? "t-1" : null }] });
    if (url === "/v1/goals/g-1/issues") return respond({ issues: [started ? { ...bare, task_id: "t-1", task_status: "running", column: "running", at_work: true } : bare] });
    if (url.startsWith("/v1/tasks")) return respond({ tasks: started ? [{ id: "t-1", title: "Crash on save", status: "running" }] : [], total: started ? 1 : 0 });
    if (url.startsWith("/v1/events")) return respond({ events: [], latest_position: 0 });
    if (url === "/v1/limits") return respond({ max_parallel: 8, max_sandboxes: 8 });
    return respond({ base: "", ticket: null });
  });

  try {
    renderAt("/goals/g-1", <GoalPage />);

    const queued = await screen.findByTestId("column-queued");
    await waitFor(() => expect(queued.textContent).toContain("Crash on save"));
    expect(screen.getByTestId("column-running").textContent).not.toContain("Crash on save");
    expect(screen.getByTestId("refreshed").textContent).toContain("updated");

    // The planner makes the task and the scheduler starts it: the stream says the goal's tasks changed
    // (task_created, task_status_changed), and the store reads the board again.
    started = true;
    const before = asked.filter((u) => u === "/v1/goals/g-1/issues").length;
    await act(() => changed({ kinds: ["task", "issue"], goal: "g-1" }));
    await waitFor(() => expect(screen.getByTestId("column-running").textContent).toContain("Crash on save"));
    expect(asked.filter((u) => u === "/v1/goals/g-1/issues").length).toBeGreaterThan(before);
    expect(asked.some((u) => u.includes("/v1/repos/") && u !== "/v1/repos/health")).toBe(false);
  } finally {
    vi.useRealTimers();
  }
});

test("the goal's page opens no stream of its own: the console's one stream brings its changes", async () => {
  const opened: string[] = [];
  vi.stubGlobal("EventSource", class { static CLOSED = 2; constructor(url: string) { opened.push(url); } addEventListener() {} close() {} });
  const active = servedGoal({ ...SAVED, status: "active", started_at: "2026-11-08T20:45:00Z" });
  const link = { ref: "github:o/a#1", repo: "o/a", state: "open", depends_on: [], refused_reason: null, picked: false, task_id: "t-1" };
  const card = { ...link, title: "Crash on save", task_status: "running", task_status_reason: null, pr_url: null, pr_state: null, checks: null, column: "running", at_work: true };
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    if (url === "/v1/goals/g-1") return respond({ ...active, issues: [link] });
    if (url === "/v1/goals/g-1/issues") return respond({ issues: [card] });
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [{ id: "t-1", title: "Crash on save", status: "running" }], total: 1 });
    if (url.startsWith("/v1/events")) return respond({ events: [], latest_position: 7 });
    if (url === "/v1/limits") return respond({ max_parallel: 8, max_sandboxes: 8 });
    return respond({ base: "", ticket: null });
  });
  renderAt("/goals/g-1", <GoalPage />);
  await waitFor(() => expect(screen.getByTestId("column-running").textContent).toContain("Crash on save"));
  await act(() => new Promise((done) => setTimeout(done, 50)));
  // The console's one stream, opened by its frame, brings the goal's changes (changes.ts). A stream of the
  // tasks' own events read the whole page again at a run's model calls and turns.
  expect(opened).toEqual([]);
});

// The goal page over a goal on `tracker` (none when null) whose issue states were read at a known time.
function renderChecked(tracker: string | null) {
  const issue = {
    ref: "jira:VL-1", title: "An issue", repo: "VL", state: "open", depends_on: [], refused_reason: null,
    task_id: null, task_status: null, task_status_reason: null, pr_url: null, pr_state: null, checks: null,
  };
  const body = { ...goal("active"), issues: [issue], ...(tracker ? { tracker } : {}), states_checked_at: "2026-11-18T07:41:00Z", states_complete: true };
  vi.stubGlobal("fetch", (url: string) => {
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    if (url.endsWith("/issues")) return respond({ issues: [], states_checked_at: body.states_checked_at, states_complete: true });
    return respond(body);
  });
  renderAt("/goals/g-1", <GoalPage />);
}

test("the states-checked line names a Jira goal's tracker, not GitHub", async () => {
  setTrackers({
    default: "github",
    trackers: [
      { scheme: "github", title: "GitHub" },
      { scheme: "jira", title: "Jira" },
    ],
  } as unknown as Trackers);
  renderChecked("jira");

  const line = await screen.findByTestId("states-checked");
  expect(line.textContent).toContain("issue states read from Jira");
  expect(line.textContent).not.toContain("GitHub");
});

test("the states-checked line says GitHub for a goal with no tracker", async () => {
  renderChecked(null);

  const line = await screen.findByTestId("states-checked");
  expect(line.textContent).toContain("issue states read from GitHub");
});

// The tab the page opens on: Plan while planning, Work while active, otherwise Overview.
test.each([
  ["not started", { ...goal("paused"), started_at: null }, "Overview"],
  ["planning", goal("planning"), "Plan"],
  ["active", goal("active"), "Work"],
  ["paused", goal("paused"), "Overview"],
  ["met", goal("met"), "Overview"],
  ["canceled", goal("canceled"), "Overview"],
])("a %s goal opens on the %s tab", async (_name, body, opens) => {
  vi.stubGlobal("EventSource", class { static CLOSED = 2; addEventListener() {} close() {} });
  vi.stubGlobal("fetch", (url: string) => {
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    return respond(body);
  });
  renderAt("/goals/g-1", <GoalPage />);

  const tab = await screen.findByRole("tab", { name: opens });
  expect(tab.getAttribute("aria-selected")).toBe("true");
  expect(screen.getAllByRole("tab").filter((t) => t.getAttribute("aria-selected") === "true")).toHaveLength(1);
});

test("the settings are in their own tab, open, with no fold", async () => {
  vi.stubGlobal("fetch", (url: string) => {
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    return respond({ ...goal("active"), planned: true, issues: [] });
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/goals/g-1"]}>
        <Routes>
          <Route path="/goals/:goalId" element={<GoalPage />} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );

  expect(screen.queryByRole("button", { name: "Show and edit settings" })).toBeNull();
  fireEvent.click(await screen.findByRole("tab", { name: "Settings" }));
  expect(await screen.findByRole("link", { name: "Change priority" })).toBeTruthy();
});

test("a link that asks for something on arrival has the page do it once, then drops it from the address", async () => {
  const heard: string[] = [];
  const hear = () => heard.push("budget");
  window.addEventListener("mh:open-settings", hear);
  vi.stubGlobal("fetch", (url: string) => (url.startsWith("/v1/tasks") ? respond({ tasks: [], total: 0 }) : respond(goal("active"))));
  let at = "";
  function Where() {
    at = useLocation().search;
    return null;
  }
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/goals/g-1?do=budget"]}>
        <Routes>
          <Route path="/goals/:goalId" element={<><GoalPage /><Where /></>} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );

  await waitFor(() => expect(heard).toEqual(["budget"]));
  window.removeEventListener("mh:open-settings", hear);
  // ?do= is taken off; the tab that holds the action stays in the address.
  await waitFor(() => expect(at).toBe("?tab=settings"));
});

test("a goal being planned shows its plan where the operator lands, with the decision and its tasks", async () => {
  const plan = {
    goal_id: "g-1",
    status: "planning",
    plan: { version: 2, source: "planner", created_at: "2026-11-25T12:00:00Z", drafts: [{ ref: "draft:1", title: "Return the review's limit", body: "Add review_usd.", repo: "o/r", depends_on: [], labels: [] }], gaps: [], invalid: [], issues: [], items: [] },
    decision: { state: "ready", says: "1 task in 1 repo. Running it may spend up to $3 of your $100 budget.", planning: true, buttons: [{ action: "approve_plan", label: "Approve and start" }, { action: "replan", label: "Plan again (up to $4)" }] },
    glance: null,
    changes: null,
    review: null,
  };
  vi.stubGlobal("fetch", (url: string) => {
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    if (url.startsWith("/v1/goals/g-1/plan")) return respond(plan);
    return respond({ ...goal("planning"), planned: true, issues: [] });
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/goals/g-1"]}>
        <Routes>
          <Route path="/goals/:goalId" element={<GoalPage />} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );

  expect((await screen.findByTestId("plan-decision-says")).textContent).toBe("1 task in 1 repo. Running it may spend up to $3 of your $100 budget.");
  expect(await screen.findByText("Return the review's limit")).toBeTruthy();
  // One place decides: the approval is the decision's button, and nothing sends the operator elsewhere to read the plan.
  expect(screen.getAllByRole("button", { name: /^Approve/ }).map((b) => b.textContent)).toEqual(["Approve and start"]);
  expect(screen.queryByRole("link", { name: /plan/i })).toBeNull();
  expect(screen.queryByTestId("planner-updates")).toBeNull();
});

test("a goal being planned has no narrative yet, and its Work tab says Muxxy is planning it", async () => {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    if (url.startsWith("/v1/goals/g-1/plan")) return respond({ goal_id: "g-1", status: "planning", plan: null, decision: { state: "drafting", says: "The planning run is writing the plan.", buttons: [], planning: true } });
    return respond({ ...goal("planning"), planned: true, issues: [] });
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/goals/g-1"]}>
        <Routes>
          <Route path="/goals/:goalId" element={<GoalPage />} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
  expect((await screen.findByTestId("plan-decision-says")).textContent).toBe("The planning run is writing the plan.");
  // Its summary is named, the story of its work waits for there to be work, and nothing says "no tasks".
  expect(screen.getByText("Goal summary")).toBeTruthy();
  expect(asked.some((url) => url.includes("/narrative"))).toBe(false);
  // The Work tab was empty while a goal planned: it showed only the specification's line (VL-15420).
  expect(screen.getByText("Muxxy is planning this goal.")).toBeTruthy();
  expect(screen.queryByText(/No tasks yet/)).toBeNull();
});

test("an ended goal with no tasks says it ended, and asks for no issue to be labeled", async () => {
  // VL-15336: a goal canceled while it was planned told its owner to label an issue for Muxxy's next sweep.
  vi.stubGlobal("fetch", (url: string) => {
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    return respond({ ...goal("canceled"), tracker: "jira", issues: [] });
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/goals/g-1?tab=work"]}>
        <Routes>
          <Route path="/goals/:goalId" element={<GoalPage />} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
  expect(await screen.findByText("The goal ended before it had any tasks.")).toBeTruthy();
  expect(screen.queryByText(/Label an open issue/)).toBeNull();
});

test("a review's open problems are in the decision's box, over Fix and Approve, and not said again under it", async () => {
  const finding = { id: "f-1", kind: "missing_work", severity: "blocking", status: "open", says: "The new event is not in the schema snapshot.", change: "Add it to registered_schemas.json.", tasks: ["dismiss-api"] };
  const plan = {
    goal_id: "g-1",
    status: "planning",
    plan: { version: 2, source: "planner", created_at: "2026-11-25T12:00:00Z", drafts: [{ ref: "draft:1", title: "Dismiss a gap", body: "Add it.", repo: "o/r", depends_on: [], labels: [] }], gaps: [], invalid: [], issues: [], items: [] },
    decision: { state: "ready", says: "The review found 1 problem, and 1 is still open.", planning: true, review_first: true, buttons: [{ action: "fix_findings", label: "Fix it (up to $4)" }, { action: "approve_plan", label: "Approve with 1 open" }] },
    glance: { tasks: 1, unsized: 0, repos: ["o/r"], may_spend_usd: "3", budget_usd: "100", can_start: 1, open_questions: 0 },
    changes: null,
    review: { reviewer: "harness:pi-review/openai:gpt-6-sol", model: "gpt-6-sol", rounds: 1, state: "done", version: 2, task_id: "t-r", summary: "", findings: [finding], groups: { blocking: ["f-1"], advice: [], fixed: [], dismissed: [] }, counts: { found: 1, fixed: 0, open: 1 } },
  };
  vi.stubGlobal("fetch", (url: string) => {
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    if (url.startsWith("/v1/goals/g-1/plan")) return respond(plan);
    return respond({ ...goal("planning"), planned: true, adversarial_review: true, issues: [] });
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/goals/g-1"]}>
        <Routes>
          <Route path="/goals/:goalId" element={<GoalPage />} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
  const problems = await screen.findByTestId("decision-findings");
  const box = screen.getByTestId("plan-decision");
  expect(box.contains(problems)).toBe(true);
  expect(problems.textContent).toContain("The new event is not in the schema snapshot.");
  // Read before the buttons it is about.
  const fix = within(box).getByRole("button", { name: "Fix it (up to $4)" });
  expect(problems.compareDocumentPosition(fix) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  // Said once: the review's own section has its summary, not the problem again.
  expect(screen.getAllByText("The new event is not in the schema snapshot.")).toHaveLength(1);
  expect(screen.getByTestId("plan-glance").textContent).toBe("1 task in r · may spend up to $3 of your $100 budget · 1 can start right away");
});

test("the figures are not said again under a decision that already says what the plan may spend", async () => {
  const finding = { id: "f-1", kind: "missing_work", severity: "blocking", status: "open", says: "The new event is not in the schema snapshot.", change: "Add it to registered_schemas.json.", tasks: ["dismiss-api"] };
  const plan = {
    goal_id: "g-1",
    status: "planning",
    plan: { version: 2, source: "planner", created_at: "2026-11-25T12:00:00Z", drafts: [{ ref: "draft:1", title: "Dismiss a gap", body: "Add it.", repo: "o/r", depends_on: [], labels: [] }], gaps: [], invalid: [], issues: [], items: [] },
    decision: { state: "ready", says: "1 task in 1 repo. Running it may spend up to $3 of your $100 budget.", planning: true, buttons: [{ action: "fix_findings", label: "Fix it (up to $4)" }, { action: "approve_plan", label: "Approve with 1 open" }] },
    glance: { tasks: 1, unsized: 0, repos: ["o/r"], may_spend_usd: "3", budget_usd: "100", can_start: 1, open_questions: 0 },
    changes: null,
    review: { reviewer: "harness:pi-review/openai:gpt-6-sol", model: "gpt-6-sol", rounds: 1, state: "done", version: 2, task_id: "t-r", summary: "", findings: [finding], counts: { found: 1, fixed: 0, open: 1 } },
  };
  vi.stubGlobal("fetch", (url: string) => {
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    if (url.startsWith("/v1/goals/g-1/plan")) return respond(plan);
    return respond({ ...goal("planning"), planned: true, adversarial_review: true, issues: [] });
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/goals/g-1"]}>
        <Routes>
          <Route path="/goals/:goalId" element={<GoalPage />} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
  await screen.findByTestId("plan-decision");
  expect(screen.queryByTestId("plan-glance")).toBeNull();
});

async function summaryHeading(source: string[] | null | undefined) {
  vi.stubGlobal("fetch", (url: string) => {
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    if (url.startsWith("/v1/goals/g-1/plan")) return respond({ goal_id: "g-1", status: "planning", plan: null, decision: { state: "drafting", says: "Drafting.", buttons: [], planning: true } });
    return respond({ ...goal("planning"), source, planned: true, issues: [] });
  });
  renderAt("/goals/g-1", <GoalPage />);
  return (await screen.findByTestId("goal-summary-heading")).textContent;
}

test.each([
  [["bug"], "Goal summary - Created from bug"],
  [["Checkout spec"], "Goal summary - Created from Checkout spec"],
  [["VL-14693"], "Goal summary - Created from VL-14693"],
  [["prompt"], "Goal summary - Created from prompt"],
  [["picked issues"], "Goal summary - Created from picked issues"],
  [["assigned issues"], "Goal summary - Created from assigned issues"],
  [["muxxy-pri-2", "picked issues"], "Goal summary - Created from muxxy-pri-2 and picked issues"],
  [["a", "b", "prompt"], "Goal summary - Created from a, b and prompt"],
  [null, "Goal summary"],
  [[], "Goal summary"],
  [undefined, "Goal summary"],
])("the summary heading for source %j is %s", async (source, heading) => {
  expect(await summaryHeading(source as string[] | null | undefined)).toBe(heading);
});

const picked = (...refs: string[]) => refs.map((ref) => ({ ref, picked: true, task_id: null, state: "open", depends_on: [], refused_reason: null }));
const PULL = "https://github.com/acme/shop/pull/12";

// The heading names the very document, label, issues or pull request, never only the kind of thing.
test.each([
  [{ type: "spec", stop: "review", stages: ["review", "improve", "plan", "build"], source: ["docs/a.md"], spec: { name: "docs/a.md", chars: 1 } }, "Review docs/a.md"],
  [{ type: "spec", stop: "build", stages: ["review", "improve", "plan", "build"], source: ["VL-9"], spec: { name: "VL-9: Exports", chars: 1 } }, "Review, improve, plan, and build from VL-9: Exports"],
  [{ type: "spec", stop: "build", stages: ["plan", "build"], source: ["docs/a.md"], spec: { name: "docs/a.md", chars: 1 } }, "Plan and build from docs/a.md"],
  [{ type: "watch", stop: "build", label: "muxxy-ui", source: ["muxxy-ui"] }, "Watch the label muxxy-ui"],
  [{ type: "self_healing", stop: "build", label: "health", source: ["health"] }, "Self-healing system, watching the label health"],
  [{ type: "pull_request", stop: "comment", source: ["pull request"], pull_request: PULL }, "Review PR #12"],
  [{ type: "pull_request", stop: "merge", source: ["pull request"], pull_request: PULL }, "Review, fix, and merge PR #12"],
  [{ type: "issues", stop: "build", label: "bug", source: ["bug"], issues: picked("jira:VL-1") }, "Plan and build issues labeled bug"],
  [{ type: "issues", stop: "plan", label: null, source: ["picked issues"], issues: picked("jira:VL-1") }, "Plan VL-1"],
  [{ type: "issues", stop: "build", label: null, source: ["picked issues"], issues: picked("jira:VL-1", "jira:VL-2", "jira:VL-3", "jira:VL-4", "jira:VL-5") }, "Plan and build VL-1, VL-2, VL-3 and 2 more"],
  [{ type: "issues", stop: "build", label: "bug", source: ["bug", "picked issues"], issues: [...picked("jira:VL-1"), { ...picked("jira:VL-2")[0], picked: false }] }, "Plan and build issues labeled bug and VL-1"],
  [{ type: "issues", stop: "build", label: null, source: ["picked issues"], start_after_pending: ["jira:VL-7"] }, "Plan and build VL-7"],
  [{ type: "issues", stop: "build", label: null, source: ["assigned issues"] }, "Plan and build issues assigned to Muxxy"],
  [{ type: "issues", stop: "build", label: null, source: null }, "Plan and build existing issues"],
  [{ type: "describe", stop: "plan", source: ["prompt"] }, "Plan from a description"],
])("the summary heading names what the goal works on: %j", async (fields, words) => {
  vi.stubGlobal("fetch", (url: string) => {
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    if (url.startsWith("/v1/goals/g-1/plan")) return respond({ goal_id: "g-1", status: "planning", plan: null, decision: { state: "drafting", says: "Drafting.", buttons: [], planning: true } });
    return respond({ ...goal("planning"), planned: true, issues: [], ...fields });
  });
  renderAt("/goals/g-1", <GoalPage />);
  const heading = await screen.findByTestId("goal-summary-heading");
  expect(heading.textContent).toBe(`Goal summary - ${words}`);
  expect(heading.title).toBe(`Goal summary - ${words}`);
});

test("the heading's document opens its text, and Overview still names it", async () => {
  const path = "docs/exports.md";
  vi.stubGlobal("fetch", (url: string) => {
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    if (url.startsWith("/v1/needs")) return respond({ needs: [], waiting: [], informs: [], tasks: [], goals: [], total: 0 });
    if (url.startsWith("/v1/goals/g-1/document-review")) return respond({ review: null });
    if (url.startsWith("/v1/goals/g-1/spec")) return respond({ name: path, text: "Export every order." });
    if (url.startsWith("/v1/goals/g-1/plan")) return respond({ goal_id: "g-1", status: "reviewing", plan: null, decision: { state: "drafting", says: "", buttons: [], planning: false } });
    return respond({ ...goal("reviewing"), type: "spec", stop: "review", source: [path], spec: { name: path, chars: 100 }, stages: ["review", "plan", "build"], stage: "review", planned: false, issues: [] });
  });
  renderAt("/goals/g-1?tab=overview", <GoalPage />);
  const heading = await screen.findByTestId("goal-summary-heading");
  expect((await screen.findByTestId("goal-spec")).textContent).toContain(path);
  fireEvent.click(within(heading).getByRole("button", { name: path }));
  expect((await screen.findByTestId("goal-spec-text")).textContent).toBe("Export every order.");
});

test("the heading links to its pull request", async () => {
  vi.stubGlobal("fetch", (url: string) => {
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    return respond({ ...goal("active"), type: "pull_request", stop: "build", pull_request: PULL, issues: [] });
  });
  renderAt("/goals/g-1", <GoalPage />);
  expect(within(await screen.findByTestId("goal-summary-heading")).getByRole("link").getAttribute("href")).toBe(PULL);
});

// The selected tab is in the address as ?tab=<id>.
function renderTabs(path: string, status = "paused") {
  vi.stubGlobal("fetch", (url: string) => {
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    // The plan's decision says whether it is still being decided.
    const planning = status === "planning";
    if (url.startsWith("/v1/goals/g-1/plan")) return respond({ ...goal(status), planned: true, issues: [], decision: { state: planning ? "ready" : "approved", says: "", buttons: [], planning } });
    return respond({ ...goal(status), planned: true, issues: [] });
  });
  const seen = { at: "", go: (_n: number) => {} };
  function Where() {
    const location = useLocation();
    const navigate = useNavigate();
    seen.at = location.search;
    seen.go = (n) => navigate(n);
    return null;
  }
  const ui = render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/goals/:goalId" element={<><GoalPage /><Where /></>} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
  return { ...ui, seen };
}

const selected = () => screen.getAllByRole("tab").filter((t) => t.getAttribute("aria-selected") === "true").map((t) => t.textContent);

test("?tab=spend opens Spend, and Back and Forward move between tabs", async () => {
  const { seen } = renderTabs("/goals/g-1?tab=spend");
  await waitFor(() => expect(screen.getAllByRole("tab").length).toBeGreaterThan(0));
  expect(selected()).toEqual(["Spend"]);
  fireEvent.click(screen.getByRole("tab", { name: "Work" }));
  await waitFor(() => expect(seen.at).toBe("?tab=work"));
  expect(selected()).toEqual(["Work"]);
  act(() => seen.go(-1));
  await waitFor(() => expect(selected()).toEqual(["Spend"]));
  act(() => seen.go(1));
  await waitFor(() => expect(selected()).toEqual(["Work"]));
});

test("a reload keeps the tab in the address", async () => {
  const first = renderTabs("/goals/g-1?tab=spend");
  await waitFor(() => expect(screen.getAllByRole("tab").length).toBeGreaterThan(0));
  const path = "/goals/g-1" + first.seen.at;
  first.unmount();
  renderTabs(path);
  await waitFor(() => expect(screen.getAllByRole("tab").length).toBeGreaterThan(0));
  expect(selected()).toEqual(["Spend"]);
});

test("an unknown ?tab= opens the default tab and adds nothing to the address", async () => {
  const { seen } = renderTabs("/goals/g-1?tab=nope");
  await waitFor(() => expect(screen.getAllByRole("tab").length).toBeGreaterThan(0));
  expect(selected()).toEqual(["Overview"]);
  expect(seen.at).toBe("?tab=nope");
});

test("a ?do= link for a plan approval opens Plan and keeps other values", async () => {
  const heard: string[] = [];
  const hear = () => heard.push("approve");
  window.addEventListener("mh:approve-plan", hear);
  const { seen } = renderTabs("/goals/g-1?do=approve&view=table", "planning");
  // The plan's own section does the approval and takes ?do= off.
  await waitFor(() => expect(heard.length).toBeGreaterThan(0));
  await waitFor(() => expect(seen.at).toBe("?view=table&tab=plan"));
  expect(selected()).toEqual(["Plan"]);
  window.removeEventListener("mh:approve-plan", hear);
});

test("a tab the person picks shows while ?do=approve still waits for a plan that has not loaded", async () => {
  // 2026-12-01: the goal's page stayed on Plan, whatever tab was clicked, until the address was edited by hand.
  const heard: string[] = [];
  const hear = () => heard.push("approve");
  window.addEventListener("mh:approve-plan", hear);
  vi.stubGlobal("fetch", (url: string) => {
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    // The plan is not read yet: the planner is still drafting it, or its read is slow.
    if (url.startsWith("/v1/goals/g-1/plan")) return new Promise<Response>(() => undefined);
    return respond({ ...goal("planning"), planned: true, issues: [] });
  });
  const seen = { at: "" };
  function Where() {
    seen.at = useLocation().search;
    return null;
  }
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/goals/g-1?do=approve&view=table"]}>
        <Routes>
          <Route path="/goals/:goalId" element={<><GoalPage /><Where /></>} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
  await waitFor(() => expect(seen.at).toBe("?do=approve&view=table&tab=plan"));
  expect(selected()).toEqual(["Plan"]);

  fireEvent.click(screen.getByRole("tab", { name: "Work" }));
  await waitFor(() => expect(selected()).toEqual(["Work"]));
  // The pick drops what the link asked for on arrival, and keeps the other values.
  expect(seen.at).toBe("?view=table&tab=work");
  fireEvent.click(screen.getByRole("tab", { name: "Spend" }));
  await waitFor(() => expect(selected()).toEqual(["Spend"]));
  expect(heard).toEqual([]);
  window.removeEventListener("mh:approve-plan", hear);
});

test.each([
  ["?do=issues", "Work", "Spend", "?tab=spend"],
  ["?do=budget", "Settings", "Overview", "?tab=overview"],
  ["?need=raise_budget", "Spend", "Work", "?tab=work"],
])("a tab picked before %s is done shows, and the link's own tab does not take over", async (link, opened, pick, address) => {
  const { seen } = renderTabs(`/goals/g-1${link}`);
  await waitFor(() => expect(selected()).toEqual([opened]));
  fireEvent.click(screen.getByRole("tab", { name: pick }));
  await waitFor(() => expect(selected()).toEqual([pick]));
  // Past the wait after which the link's action would be done.
  await act(async () => new Promise((done) => setTimeout(done, 400)));
  expect(selected()).toEqual([pick]);
  expect(seen.at).toBe(address);
});

test("a ?do=issues link, for a failed task, opens Work", async () => {
  const { seen } = renderTabs("/goals/g-1?do=issues");
  await waitFor(() => expect(seen.at).toBe("?tab=work"));
  expect(selected()).toEqual(["Work"]);
});

test("the planner's events open Settings and Work", async () => {
  renderTabs("/goals/g-1?tab=spend");
  await waitFor(() => expect(selected()).toEqual(["Spend"]));
  act(() => void window.dispatchEvent(new CustomEvent("mh:open-settings")));
  await waitFor(() => expect(selected()).toEqual(["Settings"]));
  act(() => void window.dispatchEvent(new CustomEvent("mh:show-issues")));
  await waitFor(() => expect(selected()).toEqual(["Work"]));
});

// What needs the operator, as GET /v1/needs serves it.
function served(action: string, more: Partial<ServerNeed> = {}): ServerNeed {
  return { key: `${action}:${more.task_id || "g-1"}`, what: "Why it waits.", ref: "", action: action as ServerNeed["action"], task_id: "", pr_url: "", asks: action, title: "", since: "", goal_id: "g-1", goal: "Fix issue #55", label: "", ...more };
}

// The goal's issues as the Board draws them: each issue's row, and when its read answers (now, by default).
type BoardRead = { issues: IssueProgress[]; answered?: Promise<void> };

// The goal page over a fake API whose GET /v1/needs answers what `needs.now` holds when it is read. away: the
// app opens at "/", which stands in for the Overview's Needs you: each row's Open link and its need's button.
// board: the goal's issues, for a page whose Board draws cards.
function renderNeeds(path: string, needs: { now: ServerNeed[] }, away = false, board: BoardRead = { issues: [] }) {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    if (url.startsWith("/v1/needs")) return respond({ needs: needs.now, count: needs.now.length });
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    if (url === "/v1/goals/g-1/issues" && board.issues.length) return (board.answered ?? Promise.resolve()).then(() => respond({ issues: board.issues }));
    const links = board.issues.map(({ ref, repo, state }) => ({ ref, repo, state, depends_on: [], refused_reason: null, picked: false }));
    return respond({ ...goal("active"), planned: true, issues: links });
  });
  const seen = { at: "" };
  function Where() {
    seen.at = useLocation().search;
    return null;
  }
  function NeedsYou() {
    const navigate = useNavigate();
    const rows = needsYouItems(needs.now);
    return (
      <>
        {rows.map((row) => <button key={row.key} type="button" onClick={() => navigate(row.to)}>Open {row.need.action}</button>)}
        {rows.map((row) => <NeedButton key={`b-${row.key}`} need={row.need} planning={false} goalId={row.need.goal_id} label={null} onDone={() => undefined} away />)}
      </>
    );
  }
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/" element={away ? <NeedsYou /> : null} />
          <Route path="/goals/:goalId" element={<><GoalPage /><Where /></>} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
  return { asked, seen };
}

const mark = (tab: string) => within(screen.getByRole("tab", { name: new RegExp(`^${tab}`) })).queryByTestId("tab-need-mark");

// Records what is scrolled to, by its id, or a need's card by the need's key, and where in the view it lands.
function watchScrolls() {
  const scrolled: string[] = [];
  const blocks: (string | undefined)[] = [];
  const spy = vi.spyOn(Element.prototype, "scrollIntoView").mockImplementation(function (this: Element, options?: boolean | ScrollIntoViewOptions) {
    scrolled.push(this.id || ((this as HTMLElement).dataset.needKey ?? ""));
    blocks.push(typeof options === "object" ? options.block : undefined);
  });
  return { scrolled, blocks, done: () => spy.mockRestore() };
}

// A tab with its mark. Chrome names it "Plan 1 needs you". jsdom reports the tab's two spans as inline, so the name it
// gives has no space between them.
const marked = (tab: string, says: string) => new RegExp(`^${tab} ?${says}$`);

test("a tab is marked with how many of the goal's needs are in it: Plan, Work and Spend", async () => {
  const needs = {
    now: [
      served("accept_fix"),
      served("retry", { task_id: "t-1" }),
      served("split_or_run", { ref: "github:o/r#2" }),
      served("raise_budget"),
      // Another goal's need is not this page's.
      served("approve_plan", { goal_id: "g-2" }),
    ],
  };
  renderNeeds("/goals/g-1", needs);

  expect(await screen.findByRole("tab", { name: marked("Plan", "1 needs you") })).toBeTruthy();
  expect(screen.getByRole("tab", { name: marked("Work", "2 need you") })).toBeTruthy();
  expect(screen.getByRole("tab", { name: marked("Spend", "1 needs you") })).toBeTruthy();
  expect(within(screen.getByRole("tab", { name: marked("Work", "2 need you") })).getByLabelText("2 need you").textContent).toBe("2");
  expect(mark("Overview")).toBeNull();
  expect(mark("Settings")).toBeNull();
});

test("a goal that only planned shows Build this plan once, at the top of its page", async () => {
  // 2026-12-08: a plan-only goal's Work tab said each task was Paused, and nothing said what to press. 2026-12-19: it
  // then showed Build this plan three times: in the header, the Work tab and the planner's Needs you.
  const what = "You asked for a plan only, and its 2 tasks are written. Muxxy builds the plan once you start the work.";
  renderNeeds("/goals/g-1?tab=work", { now: [served("build_plan", { what, asks: "Build this plan" })] });

  const line = await screen.findByTestId("goal-standing-buttons");
  expect(within(line).getByRole("button", { name: "Build this plan" })).toBeTruthy();
  expect(screen.getAllByRole("button", { name: "Build this plan" })).toHaveLength(1);
  expect(screen.queryByTestId("build-plan")).toBeNull();
  expect(screen.queryAllByTestId("tab-need-mark")).toHaveLength(0);
});

test("no tab is marked when nothing needs the user", async () => {
  const { asked } = renderNeeds("/goals/g-1", { now: [served("approve_plan", { goal_id: "g-2" })] });
  await waitFor(() => expect(asked.some((u) => u.startsWith("/v1/needs"))).toBe(true));
  await screen.findByRole("tab", { name: "Work" });
  await act(async () => new Promise((done) => setTimeout(done, 50)));
  expect(screen.queryAllByTestId("tab-need-mark")).toHaveLength(0);
  for (const tab of ["Overview", "Plan", "Work", "Spend", "Settings"]) expect(screen.getByRole("tab", { name: tab })).toBeTruthy();
});

test("a tab's mark goes away once a live update says the need is settled", async () => {
  const needs = { now: [served("retry", { task_id: "t-1" })] };
  renderNeeds("/goals/g-1", needs);
  expect(await screen.findByRole("tab", { name: marked("Work", "1 needs you") })).toBeTruthy();

  // The task was retried elsewhere: the stream tells the store the goal's needs changed, and it reads the list again.
  needs.now = [];
  await act(() => changed({ kinds: ["needs"], goal: "g-1" }));
  await waitFor(() => expect(screen.queryAllByTestId("tab-need-mark")).toHaveLength(0));
  expect(screen.getByRole("tab", { name: "Work" })).toBeTruthy();
});

test("a need's button on the page opens its tab and scrolls to the need", async () => {
  const scrolls = watchScrolls();
  renderNeeds("/goals/g-1?tab=overview", { now: [] });
  await waitFor(() => expect(selected()).toEqual(["Overview"]));
  act(() => void window.dispatchEvent(new CustomEvent("mh:open-need", { detail: { goalId: "g-1", action: "raise_budget" } })));
  await waitFor(() => expect(selected()).toEqual(["Spend"]));
  await waitFor(() => expect(scrolls.scrolled).toContain("goal-budget"));
  // Another goal's need opens nothing here.
  act(() => void window.dispatchEvent(new CustomEvent("mh:open-need", { detail: { goalId: "g-2", action: "retry" } })));
  await act(async () => new Promise((done) => setTimeout(done, 100)));
  expect(selected()).toEqual(["Spend"]);
  scrolls.done();
});

test.each([
  ["Open raise_budget", "Spend", "goal-budget", "?tab=spend"],
  ["Raise the budget", "Spend", "goal-budget", "?tab=spend"],
  ["Open choose_issues", "Work", "goal-issues", "?tab=work"],
])("pressing %s in Needs you opens the need's tab at the need", async (press, tab, at, address) => {
  const scrolls = watchScrolls();
  const { seen } = renderNeeds("/", { now: [served("raise_budget"), served("choose_issues", { key: "choose_issues:g-1" })] }, true);
  fireEvent.click(await screen.findByRole("button", { name: press }));

  await waitFor(() => expect(selected()).toEqual([`${tab}1`]));
  await waitFor(() => expect(scrolls.scrolled).toContain(at));
  // The need is taken off the address once it is shown, and the tab stays.
  await waitFor(() => expect(seen.at).toBe(address));
  scrolls.done();
});

// A watching goal stopped by its month's budget: the need is the Spend tab's, as a plain budget need is.
test.each([
  ["Open raise_or_stop_watching"],
  ["Raise the budget"],
])("a watching goal's month budget need marks Spend, and pressing %s in Needs you opens it", async (press) => {
  const scrolls = watchScrolls();
  const { seen } = renderNeeds("/", { now: [served("raise_or_stop_watching")] }, true);
  fireEvent.click(await screen.findByRole("button", { name: press }));

  await waitFor(() => expect(selected()).toEqual(["Spend1"]));
  expect(screen.getByRole("tab", { name: marked("Spend", "1 needs you") })).toBeTruthy();
  await waitFor(() => expect(scrolls.scrolled).toContain("goal-budget"));
  await waitFor(() => expect(seen.at).toBe("?tab=spend"));
  scrolls.done();
});

// Two issues held for the same reason, each with its own need: the planner keys each need by its issue and names
// that key on the issue's card (planner/needs.py key_of, planner/board.py need_key).
const HELD = [2, 3].map((n) => ({
  ref: `github:o/r#${n}`, repo: "o/r", state: "open", depends_on: [], refused_reason: null, title: `Held issue ${n}`,
  task_id: null, task_status: null, task_status_reason: null, pr_url: null, pr_state: null, checks: null,
  column: "attention", says: "Needs you: Edit the issue", need_key: `edit_issue:github:o/r#${n}`,
})) as IssueProgress[];
const HELD_NEEDS = HELD.map((i) => served("edit_issue", { key: i.need_key!, ref: i.ref, asks: "Edit the issue" }));
const HELD_KEY = encodeURIComponent("edit_issue:github:o/r#3");

test("an internal issue link opens the exact issue, even with the same short label and a late board read", async () => {
  const first = { ...HELD[0], ref: "mh:first-abcdef" };
  const second: IssueProgress = {
    ...HELD[1], ref: "mh:second-abcdef", opens: { kind: "waiting", to: "/tasks/t-3?issue=mh%3Asecond-abcdef", why: "Muxxy is planning it.", run: "t-3", waits_for: [] },
  };
  let answer = () => undefined as void;
  const answered = new Promise<void>((done) => (answer = done));
  const { seen } = renderNeeds(issueAddress("g-1", second.ref), { now: [] }, false, { issues: [first, second], answered });
  await waitFor(() => expect(selected()).toEqual(["Work"]));
  expect(screen.queryByRole("dialog")).toBeNull();
  await act(async () => answer());
  const panel = await screen.findByRole("dialog");
  expect(panel.textContent).toContain("mh:second-abcdef");
  expect(within(panel).getByText("Held issue 3")).toBeTruthy();
  expect(within(panel).queryByText("Held issue 2")).toBeNull();
  // The way from the panel to the page its card goes to.
  expect(within(panel).getByRole("link", { name: "Open task" }).getAttribute("href")).toBe("/tasks/t-3?issue=mh%3Asecond-abcdef");
  fireEvent.keyDown(panel, { key: "Escape" });
  await waitFor(() => expect(seen.at).toBe("?tab=work"));
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("a link to an issue without a tracker URL, task or card opens its waiting panel", async () => {
  const issue: IssueProgress = {
    ...HELD[0], ref: "other:o/r#2&3+4%", card: false,
    opens: { kind: "waiting", why: "Waiting for a repo.", waits_for: [] },
  };
  const path = issueAddress("g-1", issue.ref);
  expect(path).toBe("/goals/g-1?tab=work&issue=other%3Ao%2Fr%232%263%2B4%25");
  renderNeeds(path, { now: [] }, false, { issues: [issue] });
  const panel = within(await screen.findByRole("dialog"));
  expect(panel.getByText("Held issue 2")).toBeTruthy();
  expect(panel.getByText("Waiting for a repo.")).toBeTruthy();
  expect(panel.queryByRole("link")).toBeNull();
});

test("an unknown issue ref never opens an issue with a matching number", async () => {
  renderNeeds(issueAddress("g-1", "github:other/repo#3"), { now: [] }, false, { issues: HELD });
  const panel = within(await screen.findByRole("dialog"));
  expect(panel.getByText("This issue is no longer in this goal.")).toBeTruthy();
  expect(panel.queryByText("Held issue 3")).toBeNull();
});

test("a link to the second of two held issues with one action opens at that issue's card, and so does its button", async () => {
  const scrolls = watchScrolls();
  const { seen } = renderNeeds(`/goals/g-1?need=edit_issue&key=${HELD_KEY}`, { now: HELD_NEEDS }, false, { issues: HELD });

  await waitFor(() => expect(scrolls.scrolled).toEqual(["edit_issue:github:o/r#3"]));
  // In the middle of the view, so the page's fixed header does not cover the card's title.
  expect(scrolls.blocks).toEqual(["center"]);
  // The need and its key are taken off the address once it is shown, and the tab stays.
  await waitFor(() => expect(seen.at).toBe("?tab=work"));
  expect(selected()).toEqual(["Work2"]);

  // On the page, a button that opens the need sends its key, and lands on that need's card too.
  fireEvent.click(screen.getByRole("tab", { name: /^Overview/ }));
  act(() => void window.dispatchEvent(new CustomEvent("mh:open-need", { detail: { goalId: "g-1", action: "edit_issue", key: "edit_issue:github:o/r#2" } })));
  await waitFor(() => expect(scrolls.scrolled).toEqual(["edit_issue:github:o/r#3", "edit_issue:github:o/r#2"]));
  scrolls.done();
});

test("a link whose key no card holds opens at the top of the tab's section", async () => {
  const scrolls = watchScrolls();
  const gone = encodeURIComponent("edit_issue:github:o/r#9");
  renderNeeds(`/goals/g-1?need=edit_issue&key=${gone}`, { now: HELD_NEEDS }, false, { issues: HELD });

  await waitFor(() => expect(scrolls.scrolled).toEqual(["goal-issues"]));
  scrolls.done();
});

test("a card the Board draws after the scroll is scrolled to once it shows", async () => {
  const scrolls = watchScrolls();
  let answer = () => undefined as void;
  const answered = new Promise<void>((done) => (answer = done));
  renderNeeds(`/goals/g-1?need=edit_issue&key=${HELD_KEY}`, { now: HELD_NEEDS }, false, { issues: HELD, answered });

  // The goal's issues are not read yet: the page opens at the section, as it did before the card could be found.
  await waitFor(() => expect(scrolls.scrolled).toEqual(["goal-issues"]));
  await act(async () => answer());
  await waitFor(() => expect(scrolls.scrolled).toEqual(["goal-issues", "edit_issue:github:o/r#3"]));
  scrolls.done();
});

test.each([
  ["scrolls", (at: Window) => fireEvent.wheel(at)],
  ["presses a key", (at: Window) => fireEvent.keyDown(at, { key: "ArrowDown" })],
])("a card drawn after the person %s leaves the page where they took it", async (_what, move) => {
  const scrolls = watchScrolls();
  let answer = () => undefined as void;
  const answered = new Promise<void>((done) => (answer = done));
  renderNeeds(`/goals/g-1?need=edit_issue&key=${HELD_KEY}`, { now: HELD_NEEDS }, false, { issues: HELD, answered });

  await waitFor(() => expect(scrolls.scrolled).toEqual(["goal-issues"]));
  move(window);
  await act(async () => answer());
  await screen.findByText("Held issue 3");
  await act(async () => new Promise((done) => setTimeout(done, 100)));
  expect(scrolls.scrolled).toEqual(["goal-issues"]);
  scrolls.done();
});

test("a ?do=budget link still opens Settings", async () => {
  const { seen } = renderNeeds("/goals/g-1?do=budget", { now: [served("raise_budget")] });
  await waitFor(() => expect(seen.at).toBe("?tab=settings"));
  expect(selected()[0]).toBe("Settings");
});

test("while planning, the header timer counts the goal's total and the Planning for line counts from when the plan was asked", async () => {
  fakeTime("2026-11-22T10:01:05Z");
  vi.stubGlobal("fetch", (url: string) => {
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    if (url.startsWith("/v1/goals/g-1/plan")) {
      return respond({ goal_id: "g-1", status: "planning", plan: null, planning_task_id: "t-plan", planning_asked_at: "2026-11-22T10:00:00Z", decision: { state: "drafting", says: "Drafting.", buttons: [], planning: true } });
    }
    return respond({ ...goal("planning"), planned: true, issues: [], running_seconds: 500, running_since: "2026-11-22T09:00:00Z", running_as_of: "2026-11-22T10:01:00Z" });
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/goals/g-1"]}>
        <Routes>
          <Route path="/goals/:goalId" element={<GoalPage />} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
  const drafting = await screen.findByTestId("plan-drafting");
  await waitFor(() => expect(screen.getByTestId("running-timer").textContent).toBe("8 min 20 s"));
  expect(drafting.textContent).toContain("Planning for 1 minute.");
  await pass(60_000);
  expect(screen.getByTestId("running-timer").textContent).toBe("9 min 20 s");
  expect(screen.getByTestId("plan-drafting").textContent).toContain("Planning for 2 minutes.");
});

// A goal being planned, with the plan the planner serves for it, drawn on the tab the path names.
function showPlanning(path: string, plan: { planning_task_id: string | null; planning_asked_at: string; plan?: unknown; decision: unknown }) {
  fakeTime("2026-11-22T10:01:05Z");
  vi.stubGlobal("fetch", (url: string) => {
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    if (url.startsWith("/v1/goals/g-1/plan")) return respond({ goal_id: "g-1", status: "planning", plan: null, glance: null, changes: null, review: null, ...plan });
    return respond({ ...goal("planning"), planned: true, issues: [], running_seconds: 500, running_since: "2026-11-22T09:00:00Z", running_as_of: "2026-11-22T10:01:00Z" });
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/goals/:goalId" element={<GoalPage />} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
}

test("on the Work tab, before the Plan tab opens, the header shows the total and the Planning for line counts from the ask", async () => {
  showPlanning("/goals/g-1?tab=work", { planning_task_id: "t-plan", planning_asked_at: "2026-11-22T10:00:00Z", decision: { state: "drafting", says: "Drafting.", buttons: [], planning: true } });
  expect(await screen.findByText("Muxxy is planning this goal.")).toBeTruthy();
  await waitFor(() => expect(screen.getByTestId("running-timer").textContent).toBe("8 min 20 s"));
  fireEvent.click(screen.getByRole("tab", { name: "Plan" }));
  expect((await screen.findByTestId("plan-drafting")).textContent).toContain("Planning for 1 minute.");
  expect(screen.getByTestId("running-timer").textContent).toBe("8 min 20 s");
});

test("with a drafted plan that waits for approval, the header shows no planning count", async () => {
  showPlanning("/goals/g-1", {
    planning_task_id: null,
    planning_asked_at: "2026-11-22T10:00:00Z",
    plan: { version: 1, source: "planned", created_by: "planner", created_at: "2026-11-22T10:01:00Z", drafts: [{ draft_id: "d1", title: "Return the review's limit", body: "Add review_usd.", repo: "o/r", depends_on: [], labels: [] }], gaps: [], invalid: [], issues: [], items: [] },
    decision: { state: "ready", says: "1 task in 1 repo.", planning: true, buttons: [{ action: "approve_plan", label: "Approve and start" }] },
  });
  expect(await screen.findByText("Return the review's limit")).toBeTruthy();
  await pass(100);
  expect(screen.queryByRole("group", { name: "Time the goal has been planning" })).toBeNull();
  expect(screen.getByRole("group", { name: "Time the goal has been running" })).toBeTruthy();
});

// A sysadmin reads another user's running goal: its one move is Stop (planner/goal_moves.py stoppable), whose dialog
// asks for the reason its owner reads and sends nothing without one.
test("a goal served with Stop draws only Stop, which asks for a reason and sends it", async () => {
  const read = { ...goal("active"), title: "Their export", statement: "Let users export.", issues: [], owner: "ana@example.com", owner_name: "Ana", mine: false, moves: ["stop"] };
  const sent: { url: string; body: unknown }[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method && init.method !== "GET") sent.push({ url, body: JSON.parse(String(init.body ?? "{}")) });
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    return respond(read);
  });
  renderAt("/goals/g-1", <GoalPage />);
  expect(await screen.findByRole("heading", { name: "Their export" })).toBeTruthy();
  for (const name of ["Change goal", "Cancel goal", "Pause", "Resume"]) expect(screen.queryByRole("button", { name }), name).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Stop" }));
  const dialog = await screen.findByRole("dialog");
  fireEvent.click(within(dialog).getByRole("button", { name: "Stop the goal" }));
  expect((await within(dialog).findByTestId("confirm-failed")).textContent).toContain("Write the reason first.");
  expect(sent).toEqual([]);
  fireEvent.change(within(dialog).getByLabelText(/Reason/), { target: { value: "  It works on the wrong repo. " } });
  fireEvent.click(within(dialog).getByRole("button", { name: "Stop the goal" }));
  await waitFor(() => expect(sent).toEqual([{ url: "/v1/goals/g-1/stop", body: { reason: "It works on the wrong repo." } }]));
});

// On Muxxy's own repo a sysadmin may also cancel the goal's tasks, a paused goal's too (planner/goal_moves.py
// may_cancel_tasks), for a reason its owner reads.
test("a goal served with Cancel tasks asks for a reason and sends it to its own route", async () => {
  const read = { ...goal("paused"), title: "Faster checks", statement: "Make them faster.", issues: [], owner: "ana@example.com", owner_name: "Ana", mine: false, moves: ["cancel_tasks"] };
  const sent: { url: string; body: unknown }[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method && init.method !== "GET") sent.push({ url, body: JSON.parse(String(init.body ?? "{}")) });
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    return respond(read);
  });
  renderAt("/goals/g-1", <GoalPage />);
  expect(await screen.findByRole("heading", { name: "Faster checks" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Stop" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Cancel tasks" }));
  const dialog = await screen.findByRole("dialog");
  expect(dialog.textContent).toContain("one that is ready to merge included");
  // This goal is paused already, so the dialog promises a pause only to one that runs.
  expect(dialog.textContent).toContain("If the goal is running, it pauses");
  fireEvent.click(within(dialog).getByRole("button", { name: "Cancel the tasks" }));
  expect((await within(dialog).findByTestId("confirm-failed")).textContent).toContain("Write the reason first.");
  expect(sent).toEqual([]);
  fireEvent.change(within(dialog).getByLabelText(/Reason/), { target: { value: " It changes the deploy. " } });
  fireEvent.click(within(dialog).getByRole("button", { name: "Cancel the tasks" }));
  await waitFor(() => expect(sent).toEqual([{ url: "/v1/goals/g-1/cancel-tasks", body: { reason: "It changes the deploy." } }]));
});

// A sysadmin reads another user's goal: the planner serves it with no move the reader may make
// (planner/goal_moves.py), and the page draws each control only when its move is in that list.
test.each(["active", "paused", "planning", "canceled"])("a %s goal served with no move draws no control that changes it", async (status) => {
  const read = { ...goal(status), title: "Their export", statement: "Let users export.", max_usd: "10", issues: [], owner: "ana@example.com", owner_name: "Ana", mine: false, moves: [] };
  const sent: string[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method && init.method !== "GET") sent.push(`${init.method} ${url}`);
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    return respond(read);
  });
  renderAt("/goals/g-1", <GoalPage />);
  expect(await screen.findByRole("heading", { name: "Their export" })).toBeTruthy();
  expect(screen.getByText("Let users export.")).toBeTruthy();
  for (const name of ["Change goal", "Cancel goal", "Pause", "Resume", "Reopen goal", "Start", "Raise budget"]) expect(screen.queryByRole("button", { name }), name).toBeNull();
  expect(screen.queryByRole("link", { name: "Change description" })).toBeNull();
  expect(screen.queryByText("Improve with AI")).toBeNull();
  // The title reads as a heading, not a field.
  fireEvent.click(screen.getByText("Their export"));
  expect(screen.queryByLabelText("Title")).toBeNull();
  // The Settings tab shows the settings, with no pencil.
  fireEvent.click(screen.getByRole("tab", { name: "Settings" }));
  await screen.findByRole("tabpanel");
  expect(screen.queryAllByRole("link", { name: /^Change / })).toHaveLength(0);
  expect(screen.queryAllByRole("button", { name: /^Edit / })).toHaveLength(0);
  expect(sent).toEqual([]);
});

// What the person may do with a goal comes from its row (`access`, owners.give): one who may only read it, such as a
// Muxxy dev on a goal Muxxy runs on itself, is drawn no control that changes it, and a line says who can.
// Every button on the page and in any dialog it opens is pressed, and none sends anything.
async function pressEveryButton(): Promise<void> {
  for (const button of screen.queryAllByRole("button")) {
    if (!button.isConnected) continue;
    fireEvent.click(button);
    for (const dialog of screen.queryAllByRole("dialog")) for (const inner of within(dialog).queryAllByRole("button")) fireEvent.click(inner);
  }
  await settle();
}

// Lets the page draw what its reads answered.
const settle = () => act(() => new Promise<void>((resolve) => setTimeout(resolve, 20)));

// A goal as the planner serves it to a reader, with a task of its own the reader reads too.
function readOnly(more: Record<string, unknown>) {
  const read = { ...goal("active"), title: "Fix the planner's crash", statement: "Stop the planner crashing on a long plan.", max_usd: "10", issues: [], mine: false, access: "read", moves: [], ...more };
  const sent: string[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method && init.method !== "GET") sent.push(`${init.method} ${url}`);
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [{ id: "t-1", title: "Guard the plan's length", status: "failed", goal_id: "g-1", mine: false, access: "read", standing: { moves: [] } }], total: 1 });
    if (url === "/v1/needs") return respond({ needs: [], waiting: [], informs: [] });
    if (url.startsWith("/v1/goals?")) return respond({ goals: [], total: 0 });
    return respond(read);
  });
  renderAt("/goals/g-1", <GoalPage />);
  return sent;
}

test("on a goal Muxxy runs on itself, a Muxxy dev reads it all, is drawn nothing that changes it, and is told a sysadmin can", async () => {
  const sent = readOnly({ audience: "sysadmin", owner: "system", owner_name: "Muxxy", created_by: "system" });
  expect(await screen.findByRole("heading", { name: "Fix the planner's crash" })).toBeTruthy();
  expect(screen.getByTestId("read-only").textContent).toBe("Read only. Only an admin can change this");
  expect(screen.getByText("Stop the planner crashing on a long plan.")).toBeTruthy();
  for (const name of ["Change goal", "Cancel goal", "Pause", "Stop", "Get 1 task moving"]) expect(screen.queryByRole("button", { name }), name).toBeNull();
  for (const tab of ["Overview", "Plan", "Work", "Spend", "Settings"]) {
    fireEvent.click(screen.getByRole("tab", { name: tab }));
    await settle();
    await pressEveryButton();
  }
  expect(screen.queryAllByRole("button", { name: /^Edit / })).toHaveLength(0);
  expect(sent).toEqual([]);
});

// A Muxxy dev reads a teammate's goal on Muxxy's repo: its spend is its owner's alone, so the planner leaves out every
// spend field, and the page draws nothing where they would be, never $0.
test("on a teammate's goal, a Muxxy dev is told its owner can change it, and sees no spend", async () => {
  // A field left undefined is left out of the answer.
  const sent = readOnly({ max_usd: undefined, cost_usd: undefined, spent_usd: undefined, owner: "ana@example.com", owner_name: "Ana" });
  expect(await screen.findByRole("heading", { name: "Fix the planner's crash" })).toBeTruthy();
  expect(screen.getByTestId("read-only").textContent).toBe("Read only. Only its owner, Ana, can change this");
  expect(screen.queryByRole("tab", { name: "Spend" })).toBeNull();
  expect(screen.queryByText(/\$/)).toBeNull();
  expect(within(screen.getByTestId("goal-summary")).queryByText("Budget")).toBeNull();
  expect(sent).toEqual([]);
});

test("on their own goal the owner is drawn every control as before, and no line about who can change it", async () => {
  vi.stubGlobal("fetch", (url: string) => (url.startsWith("/v1/tasks") ? respond({ tasks: [], total: 0 }) : respond({ ...goal("active"), mine: true, access: "change" })));
  renderAt("/goals/g-1", <GoalPage />);
  expect(await screen.findByRole("button", { name: "Pause" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Change goal" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Cancel goal" })).toBeTruthy();
  expect(screen.queryByTestId("read-only")).toBeNull();
  expect(screen.getByRole("tab", { name: "Spend" })).toBeTruthy();
});

// Every tab the page selects, in order, without repeats.
function recordTabs(): string[] {
  const seen: string[] = [];
  const look = () => {
    const name = screen.queryAllByRole("tab").find((t) => t.getAttribute("aria-selected") === "true")?.textContent?.replace(/\d+$/, "");
    if (name && seen[seen.length - 1] !== name) seen.push(name);
  };
  new MutationObserver(look).observe(document.body, { subtree: true, childList: true, attributes: true, attributeFilter: ["aria-selected"] });
  look();
  return seen;
}

test("a held row that says planning, then a fresh read that says active, draws one tab", async () => {
  vi.stubGlobal("EventSource", class { static CLOSED = 2; addEventListener() {} close() {} });
  let served = "planning";
  vi.stubGlobal("fetch", (url: string) => (url.startsWith("/v1/tasks") ? respond({ tasks: [], total: 0 }) : url.includes("/plan") ? respond({}) : respond(goal(served))));
  await readNow(api.goal("g-1"));
  served = "active";
  const seen = recordTabs();
  renderAt("/goals/g-1", <GoalPage />);
  await screen.findByRole("tab", { name: "Plan" });
  await waitFor(() => expect(screen.getByRole("button", { name: "Pause" })).toBeTruthy());
  expect(seen).toEqual(["Plan"]);
});

test("a goal that goes from planning to active with its page open stays on Plan", async () => {
  vi.stubGlobal("EventSource", class { static CLOSED = 2; addEventListener() {} close() {} });
  let served = "planning";
  vi.stubGlobal("fetch", (url: string) => (url.startsWith("/v1/tasks") ? respond({ tasks: [], total: 0 }) : url.includes("/plan") ? respond({}) : respond(goal(served))));
  renderAt("/goals/g-1", <GoalPage />);
  await screen.findByRole("tab", { name: "Plan" });
  expect(screen.getByRole("tab", { name: "Plan" }).getAttribute("aria-selected")).toBe("true");
  served = "active";
  await act(() => readNow(api.goal("g-1")));
  await screen.findByRole("button", { name: "Pause" });
  expect(screen.getByRole("tab", { name: "Plan" }).getAttribute("aria-selected")).toBe("true");
});

test("going from one goal to another in the same page opens the second on the tab its own status names", async () => {
  vi.stubGlobal("EventSource", class { static CLOSED = 2; addEventListener() {} close() {} });
  vi.stubGlobal("fetch", (url: string) => {
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    if (url.includes("/plan")) return respond({});
    if (url === "/v1/goals/g-2") return respond({ ...goal("paused"), id: "g-2" });
    return respond(goal("active"));
  });
  function Go() {
    const navigate = useNavigate();
    return <button onClick={() => navigate("/goals/g-2")}>Next goal</button>;
  }
  renderAt("/goals/g-1", <><Go /><GoalPage /></>);
  await screen.findByRole("tab", { name: "Work" });
  expect(screen.getByRole("tab", { name: "Work" }).getAttribute("aria-selected")).toBe("true");
  fireEvent.click(screen.getByRole("button", { name: "Next goal" }));
  await waitFor(() => expect(screen.getByRole("tab", { name: "Overview" }).getAttribute("aria-selected")).toBe("true"));
});

// Two goals and links between them, as the left list has: g-1 is active (Work), g-2 paused (Overview).
function renderTwoGoals(path = "/goals/g-1", first = { status: "active" }) {
  vi.stubGlobal("EventSource", class { static CLOSED = 2; addEventListener() {} close() {} });
  vi.stubGlobal("fetch", (url: string) => {
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    if (url.includes("/plan")) return respond({});
    if (url.startsWith("/v1/goals/g-2")) return respond({ ...goal("paused"), id: "g-2" });
    return respond(goal(first.status));
  });
  function Go() {
    const navigate = useNavigate();
    return (
      <>
        <button onClick={() => navigate("/goals/g-1")}>First goal</button>
        <button onClick={() => navigate("/goals/g-2")}>Second goal</button>
        <button onClick={() => navigate(-1)}>Back</button>
      </>
    );
  }
  return renderAt(path, <><Go /><GoalPage /></>);
}
const press = (name: string) => fireEvent.click(screen.getByRole("button", { name }));
const opensOn = (name: string) => waitFor(() => expect(selected()).toEqual([name]));

test("a goal opens again on the tab it was left on, and draws no other tab first", async () => {
  renderTwoGoals();
  await screen.findByRole("tab", { name: "Work" });
  await opensOn("Work");
  fireEvent.click(screen.getByRole("tab", { name: "Spend" }));
  await opensOn("Spend");
  press("Second goal");
  // The other goal was never left on a tab: its status says.
  await opensOn("Overview");
  const seen = recordTabs();
  press("First goal");
  await opensOn("Spend");
  expect(seen).toEqual(["Overview", "Spend"]);
});

test("a goal's tab is still known after the page goes, and pressing the open goal in the list keeps it", async () => {
  const first = renderTwoGoals("/goals/g-1?tab=settings");
  await screen.findByRole("tab", { name: "Settings" });
  await opensOn("Settings");
  press("First goal");
  await opensOn("Settings");
  first.unmount();
  const seen = recordTabs();
  renderTwoGoals();
  await screen.findByRole("tab", { name: "Settings" });
  expect(seen).toEqual(["Settings"]);
});

test("Back to a goal's address with no tab shows the tab it opened on, not the one picked after", async () => {
  renderTwoGoals();
  await screen.findByRole("tab", { name: "Work" });
  fireEvent.click(screen.getByRole("tab", { name: "Spend" }));
  await opensOn("Spend");
  press("Back");
  await opensOn("Work");
});

test("a tab the goal's status opened is not kept: a goal left while planning opens on Work once it is active", async () => {
  const first = { status: "planning" };
  renderTwoGoals("/goals/g-1", first);
  await screen.findByRole("tab", { name: "Plan" });
  await opensOn("Plan");
  press("Second goal");
  await opensOn("Overview");
  first.status = "active";
  await act(() => readNow(api.goal("g-1")));
  press("First goal");
  await opensOn("Work");
});

test.each([["a tab the page no longer has", JSON.stringify([["g-1", "gone"]])], ["text that is no list", "{"]])("a kept record with %s opens the goal on its status's tab", async (_what, kept) => {
  localStorage.setItem(KEPT_TABS, kept);
  renderTwoGoals();
  await screen.findByRole("tab", { name: "Work" });
  expect(selected()).toEqual(["Work"]);
});

// The issues' progress comes after the goal. The Table stood in for the Board until then, for half a second.
test("an active goal shows no Table while its Board is read, and the Table when that read fails", async () => {
  vi.stubGlobal("EventSource", class { static CLOSED = 2; addEventListener() {} close() {} });
  const link = { ref: "github:o/r#1", repo: "o/r", state: "open", depends_on: [], refused_reason: null, picked: false };
  let answer: (served: Response | Promise<Response>) => void = () => undefined;
  vi.stubGlobal("fetch", (url: string) => {
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    if (url.includes("/plan")) return respond({});
    if (url.startsWith("/v1/goals/g-1/issues")) return new Promise<Response>((resolve) => { answer = resolve; });
    return respond({ ...goal("active"), issues: [link] });
  });
  renderAt("/goals/g-1", <GoalPage />);
  expect(await screen.findByText("Reading the issues.")).toBeTruthy();
  expect(screen.queryByTestId("issue-row-github:o/r#1")).toBeNull();
  await act(async () => answer(respond({ detail: "no such goal" }, 404)));
  expect(await screen.findByTestId("issue-row-github:o/r#1")).toBeTruthy();
  expect(screen.queryByText("Reading the issues.")).toBeNull();
});

test("pausing an active goal with its Board showing keeps the Board", async () => {
  vi.stubGlobal("EventSource", class { static CLOSED = 2; addEventListener() {} close() {} });
  let status = "active";
  const link = { ref: "github:o/r#1", repo: "o/r", state: "open", depends_on: [], refused_reason: null, picked: false };
  const row = { ...link, title: "Crash on save", task_id: null, task_status: null, task_status_reason: null, pr_url: null, pr_state: null, checks: null, column: "queued" };
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method === "POST") {
      status = "paused";
      return respond(goal(status));
    }
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    if (url === "/v1/goals/g-1/issues") return respond({ issues: [row] });
    return respond({ ...goal(status), issues: [link] });
  });
  renderAt("/goals/g-1", <GoalPage />);
  await screen.findByTestId("column-queued");
  fireEvent.click(await screen.findByRole("button", { name: "Pause" }));
  await screen.findByRole("button", { name: "Resume" });
  expect(screen.getByTestId("column-queued")).toBeTruthy();
});
