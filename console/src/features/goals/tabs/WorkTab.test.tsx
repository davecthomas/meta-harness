// Created by the meta-harness in run t-e507d448f926:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { WorkTab } from "./WorkTab";
import type { GoalTabProps } from "./types";
import { theme } from "../../../theme";
import { resetCards } from "../boardLimit";
import { OPEN_NEED } from "../needActions";
import { useTabNeeds } from "./needMarks";

afterEach(() => vi.unstubAllGlobals());

test("the goal's Table view shows Running time, and keeps Issue state, Waits on, Undo split and Remove", async () => {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ needs: [], waiting: [], informs: [], tasks: [], goals: [], total: 0 }), { status: 200, headers: { "Content-Type": "application/json" } })));
  const task = {
    id: "t-1", title: "Fix the crash", repo: "o/r", task_type: "code", status: "queued", external_ref: "github:o/r#8",
    created_at: "2026-11-08T20:00:00Z", updated_at: "2026-11-08T20:50:00Z", run_seconds: 3720, pr_url: null,
  };
  const props = {
    goal: { id: "g-1", status: "met", ended: false, tracker: "github", issues: [{ ref: "github:o/r#8", task_id: "t-1", state: "closed", depends_on: ["github:o/r#7"], refused_reason: null }] },
    tasks: { "t-1": task },
    open: true, changes: true, followUp: true,
    status: "met",
    progress: [{ ref: "github:o/r#8", task_id: "t-1", state: "closed", depends_on: ["github:o/r#7"], refused_reason: null, repo: "o/r", removable: true, card: true }],
    spend: {},
    taskSteps: {},
    waiting: null,
    states: null,
    refreshed: null,
    refreshError: null,
    reload: () => {},
    showSpend: () => {},
  } as unknown as GoalTabProps;
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <WorkTab {...props} />
      </MemoryRouter>
    </MantineProvider>,
  );
  const table = within(await screen.findByTestId("rows-table"));
  const heads = table.getAllByRole("columnheader").map((h) => h.textContent);
  expect(heads).toEqual(["Task", "Issue state", "Status", "Pull request", "Running time", "Waits on", "Last updated", ""]);
  expect(table.getByText("1 h 02 min 00 s")).toBeTruthy();
  expect(table.getByTestId("waits-on").textContent).toContain("#7");
  expect(table.getByRole("button", { name: /Remove/ })).toBeTruthy();
  expect(table.queryByText("Remove from goal", { selector: "a, button" })).toBeNull();
});

test("a row the planner does not mark removable has no Remove button", async () => {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ needs: [], waiting: [], informs: [], tasks: [], goals: [], total: 0 }), { status: 200, headers: { "Content-Type": "application/json" } })));
  const task = {
    id: "t-1", title: "Fix the crash", repo: "o/r", task_type: "code", status: "running", external_ref: "github:o/r#8",
    created_at: "2026-11-08T20:00:00Z", updated_at: "2026-11-08T20:50:00Z", run_seconds: 60, pr_url: null,
  };
  const props = {
    goal: { id: "g-1", status: "active", ended: false, tracker: "github", issues: [{ ref: "github:o/r#8", task_id: "t-1", state: "open", depends_on: [], refused_reason: null }] },
    tasks: { "t-1": task }, open: true, changes: true, followUp: true, status: "active", progress: [{ ref: "github:o/r#8", task_id: "t-1", state: "open", depends_on: [], refused_reason: null, repo: "o/r", removable: false, card: true }], spend: {}, taskSteps: {}, waiting: null, states: null,
    refreshed: null, refreshError: null, reload: () => {}, showSpend: () => {},
  } as unknown as GoalTabProps;
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <WorkTab {...props} />
      </MemoryRouter>
    </MantineProvider>,
  );
  fireEvent.click(await screen.findByText("Table"));
  await screen.findByTestId("rows-table");
  expect(screen.queryByRole("button", { name: /Remove/ })).toBeNull();
});

test("an active watching goal with no issue says what it watches and that none is open", async () => {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ needs: [], waiting: [], informs: [], tasks: [], goals: [], total: 0 }), { status: 200, headers: { "Content-Type": "application/json" } })));
  const props = {
    goal: { id: "g-1", status: "active", ended: false, tracker: "github", label: "mh:fix", planning: false, watch: { repos: [], since: "2026-11-01T10:00:00Z", stopped_at: null, read_at: "2026-11-01T10:00:10Z", last: null }, issues: [] },
    tasks: {}, open: true, changes: true, followUp: true, status: "active", progress: [], spend: {}, taskSteps: {}, waiting: null, states: null,
    refreshed: null, refreshError: null, reload: () => {}, showSpend: () => {},
  } as unknown as GoalTabProps;
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <WorkTab {...props} />
      </MemoryRouter>
    </MantineProvider>,
  );
  expect(await screen.findByText("Watching mh:fix. No open issues.")).toBeTruthy();
});

test("an issue's repo reason shows beside it", async () => {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ needs: [], waiting: [], informs: [], tasks: [], goals: [], total: 0 }), { status: 200, headers: { "Content-Type": "application/json" } })));
  // A paused goal opens on the Table, whose rows show it.
  const props = {
    goal: { id: "g-1", status: "paused", ended: false, tracker: "github", issues: [{ ref: "github:o/r#8", task_id: null, state: "open", depends_on: [], refused_reason: null, repo_reason: "It holds the API." }] },
    tasks: {}, open: true, changes: true, followUp: true, status: "paused", progress: null, spend: {}, taskSteps: {}, waiting: null, states: null,
    refreshed: null, refreshError: null, reload: () => {}, showSpend: () => {},
  } as unknown as GoalTabProps;
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <WorkTab {...props} />
      </MemoryRouter>
    </MantineProvider>,
  );
  expect((await screen.findAllByTestId("repo-reason"))[0].textContent).toBe("It holds the API.");
});

test("a goal not started says when its tasks appear", async () => {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ needs: [], waiting: [], informs: [], tasks: [], goals: [], total: 0 }), { status: 200, headers: { "Content-Type": "application/json" } })));
  const props = {
    goal: { id: "g-1", status: "active", ended: false, tracker: "github", issues: [] },
    tasks: {}, open: true, changes: true, followUp: true, status: "not_started", progress: null, spend: {}, taskSteps: {}, waiting: null, states: null,
    refreshed: null, refreshError: null, reload: () => {}, showSpend: () => {},
  } as unknown as GoalTabProps;
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <WorkTab {...props} />
      </MemoryRouter>
    </MantineProvider>,
  );
  expect(await screen.findByText("No tasks yet. They appear when the goal starts.")).toBeTruthy();
});

test("a goal with no issue yet links its Change goal words to the Change goal page", async () => {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ needs: [], waiting: [], informs: [], tasks: [], goals: [], total: 0 }), { status: 200, headers: { "Content-Type": "application/json" } })));
  const props = {
    goal: { id: "g-1", status: "planning", ended: false, tracker: "github", label: "mh:fix", issues: [] },
    tasks: {}, open: true, changes: true, followUp: true, status: "planning", progress: null, spend: {}, taskSteps: {}, waiting: [], states: null,
    refreshed: null, refreshError: null, reload: () => {}, showSpend: () => {},
  } as unknown as GoalTabProps;
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <WorkTab {...props} />
      </MemoryRouter>
    </MantineProvider>,
  );
  const link = await screen.findByRole("link", { name: "Change goal" });
  expect(link.getAttribute("href")).toBe("/goals/g-1/change?step=3");
});

test("in the Table an issue in planning opens its page, as its card does, and one planned again its build's", async () => {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ needs: [], waiting: [], informs: [], tasks: [], goals: [], total: 0 }), { status: 200, headers: { "Content-Type": "application/json" } })));
  const issue = (n: number) => ({ ref: `github:o/r#${n}`, task_id: null, state: "open", depends_on: [], refused_reason: null });
  const props = {
    goal: { id: "g-1", status: "met", ended: false, tracker: "github", issues: [issue(8), issue(9)] },
    tasks: {}, open: true, changes: true, followUp: true, status: "met", spend: {}, taskSteps: {}, waiting: null, states: null,
    progress: [
      { ...issue(8), repo: "o/r", title: "Planned one", opens: { kind: "waiting", to: "/tasks/t-plan?issue=github%3Ao%2Fr%238", why: "Muxxy is planning it.", run: "t-plan", waits_for: [] } },
      { ...issue(9), repo: "o/r", title: "Planned again", opens: { kind: "task", to: "/tasks/t-9", task_id: "t-9" } },
    ],
    refreshed: null, refreshError: null, reload: () => {}, showSpend: () => {},
  } as unknown as GoalTabProps;
  const place = { now: "" };
  function Place() {
    const { pathname, search, hash } = useLocation();
    place.now = pathname + search + hash;
    return null;
  }
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <Place />
        <WorkTab {...props} />
      </MemoryRouter>
    </MantineProvider>,
  );
  const table = within(await screen.findByTestId("rows-table"));
  expect(table.getByRole("link", { name: "Planned again" }).getAttribute("href")).toBe("/tasks/t-9");
  expect(table.getByRole("link", { name: "Planned one" }).getAttribute("href")).toBe("/tasks/t-plan?issue=github%3Ao%2Fr%238");
  expect(table.queryByText("No task")).toBeNull();
  // A click anywhere on the row goes there too.
  fireEvent.click(table.getByTestId("issue-row-github:o/r#8"));
  expect(place.now).toBe("/tasks/t-plan?issue=github%3Ao%2Fr%238");
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("in the Table an issue with no task opens the waiting panel with its reason", async () => {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ needs: [], waiting: [], informs: [], tasks: [], goals: [], total: 0 }), { status: 200, headers: { "Content-Type": "application/json" } })));
  const issue = { ref: "github:o/r#8", task_id: null, state: "open", depends_on: [], refused_reason: null };
  const props = {
    goal: { id: "g-1", status: "met", ended: false, tracker: "github", issues: [issue] },
    tasks: {}, open: true, changes: true, followUp: true, status: "met", spend: {}, taskSteps: {}, waiting: null, states: null,
    progress: [{ ...issue, repo: "o/r", title: "Queued one", opens: { kind: "waiting", why: "It waits for the Wednesday window.", waits_for: [] } }],
    refreshed: null, refreshError: null, reload: () => {}, showSpend: () => {},
  } as unknown as GoalTabProps;
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <WorkTab {...props} />
      </MemoryRouter>
    </MantineProvider>,
  );
  fireEvent.click((await screen.findAllByRole("button", { name: "Show why there is no task for Queued one" }))[0]);
  expect(within(screen.getByRole("dialog")).getByText("It waits for the Wednesday window.")).toBeTruthy();
});

test("a split issue that carries its part's need counts once: the panel and Needs attention name only the part", async () => {
  // VL-16366 was split, and its part VL-16367 failed. The planner names the part's need on both (need_key), and
  // serves the split issue with no card (planner/board.py card): its part does its work.
  const need = { key: "retry-t-7", action: "retry", asks: "Retry it", what: "Its task failed.", title: "Fix the export", since: "", goal_id: "g-1", goal: "G", label: "", ref: "jira:VL-16367", task_id: "t-7" };
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ needs: [need], waiting: [], informs: [], tasks: [], goals: [], total: 0 }), { status: 200, headers: { "Content-Type": "application/json" } })));
  const whole = { ref: "jira:VL-16366", task_id: "t-6", state: "open", depends_on: [], refused_reason: null };
  const part = { ref: "jira:VL-16367", task_id: "t-7", state: "open", depends_on: [], refused_reason: null };
  const task = (id: string, title: string, status: string, ref: string) => ({
    id, title, repo: "o/r", task_type: "code", status, external_ref: ref, created_at: "2026-12-15T20:00:00Z", updated_at: "2026-12-15T20:50:00Z", run_seconds: 60, pr_url: null,
  });
  const props = {
    goal: { id: "g-1", status: "active", ended: false, tracker: "jira", issues: [whole, part] },
    // The split issue's own task closed when it was split.
    tasks: { "t-6": task("t-6", "Rework the export", "closed", whole.ref), "t-7": task("t-7", "Fix the export", "failed", part.ref) },
    open: true, changes: true, followUp: true, status: "active", spend: {}, taskSteps: {}, waiting: null, states: null,
    progress: [
      { ...whole, repo: "o/r", title: "Rework the export", task_status: "closed", split_in_place: true, card: false, was_split: true, split_into: [part.ref], need_ref: part.ref, need_key: need.key, column: "attention", says: "VL-16367 needs you", opens: { kind: "parts", parts: [{ ref: part.ref, task_id: "t-7" }] } },
      { ...part, repo: "o/r", title: "Fix the export", task_status: "failed", need_key: need.key, column: "attention", says: "Needs you: Retry it", opens: { kind: "task", task_id: "t-7" }, diagnosis: { kind: "fix_rounds", summary: "The task failed", cause: "Its checks failed.", fix: "Retry it.", remedies: ["retry"], detail: "" } },
    ],
    refreshed: null, refreshError: null, reload: () => {}, showSpend: () => {},
  } as unknown as GoalTabProps;
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <WorkTab {...props} />
      </MemoryRouter>
    </MantineProvider>,
  );
  const panel = await screen.findByTestId("goal-failures");
  expect(panel.textContent).toContain("1 issue needs you");
  expect(screen.queryByTestId("goal-failures-rest")).toBeNull();
  const attention = screen.getByTestId("column-attention");
  expect(within(attention).getAllByTestId("issue-card")).toHaveLength(1);
  expect(within(attention).getByText("1")).toBeTruthy();

  // The Table lists it as split into its part: it opens the part, with no task, status or Remove of its own.
  fireEvent.click(screen.getByRole("radio", { name: "Table" }));
  const row = within((await screen.findAllByTestId("issue-row-jira:VL-16366"))[0]);
  expect(row.getByRole("button", { name: "Show the parts of Rework the export" })).toBeTruthy();
  expect(row.queryByRole("link", { name: /Rework the export/ })).toBeNull();
  expect(row.queryByText("Done")).toBeNull();
  expect(row.queryByRole("button", { name: /Remove/ })).toBeNull();
});

test("a goal's own task, which no issue holds, is drawn on the Board and the Table with its stage", async () => {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ needs: [], waiting: [], informs: [], tasks: [], goals: [], total: 0 }), { status: 200, headers: { "Content-Type": "application/json" } })));
  const task = {
    id: "t-9", title: "Review the document: exports.md", repo: "o/r", task_type: "plan", kind: "document_review", status: "running", external_ref: "",
    created_at: "2026-11-08T20:00:00Z", updated_at: "2026-11-08T20:50:00Z", run_seconds: 60, pr_url: null,
  };
  const row = {
    ref: "task:t-9", stage: "Review", title: task.title, task_id: "t-9", task_status: "running", shown: "running", column: "running",
    says: "Running now", says_shown: false, card: true, depends_on: [], opens: { kind: "task", task_id: "t-9" },
  };
  const props = {
    goal: { id: "g-1", status: "active", ended: false, tracker: "github", issues: [] },
    tasks: { "t-9": task }, open: true, changes: true, followUp: true, status: "active", progress: [], ownTasks: [row], spend: {}, taskSteps: {}, waiting: null, states: null,
    refreshed: null, refreshError: null, reload: () => {}, showSpend: () => {},
  } as unknown as GoalTabProps;
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <WorkTab {...props} />
      </MemoryRouter>
    </MantineProvider>,
  );
  expect((await screen.findByTestId("card-stage")).textContent).toBe("Review");
  expect(screen.getAllByText("Review the document: exports.md").length).toBeGreaterThan(0);
  expect(screen.queryByText(/No issues yet/)).toBeNull();
  fireEvent.click(screen.getByText("Table"));
  const table = within(await screen.findByTestId("rows-table"));
  expect(table.getByText("Review the document: exports.md")).toBeTruthy();
  expect(table.getByTestId("row-stage").textContent).toBe("Review");
});

test("the Table lists issues and the goal's own tasks newest change first, and a row with no time last", async () => {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ needs: [], waiting: [], informs: [], tasks: [], goals: [], total: 0 }), { status: 200, headers: { "Content-Type": "application/json" } })));
  const issue = (n: number) => ({ ref: `github:o/r#${n}`, task_id: null, state: "open", depends_on: [], refused_reason: null });
  const read = (n: number, changed_at: string | null) => ({ ...issue(n), repo: "o/r", title: `Issue ${n}`, card: true, changed_at });
  const props = {
    // Linked order is 1, 2, 3, so the time alone must reorder them.
    goal: { id: "g-1", status: "met", ended: false, tracker: "github", issues: [issue(1), issue(2), issue(3)] },
    tasks: {}, open: true, changes: true, followUp: true, status: "met", spend: {}, taskSteps: {}, waiting: null, states: null,
    progress: [read(1, "2026-01-01T00:00:00Z"), read(2, null), read(3, "2026-03-01T00:00:00Z")],
    ownTasks: [{ ref: "task:t-9", task_id: null, title: "Review the plan", stage: "review", changed_at: "2026-02-01T00:00:00Z" }],
    refreshed: null, refreshError: null, reload: () => {}, showSpend: () => {},
  } as unknown as GoalTabProps;
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <WorkTab {...props} />
      </MemoryRouter>
    </MantineProvider>,
  );
  fireEvent.click(await screen.findByText("Table"));
  await screen.findByTestId("rows-table");
  const order = screen.getAllByTestId(/^issue-row-/).map((r) => r.getAttribute("data-testid"));
  expect(order).toEqual(["issue-row-github:o/r#3", "issue-row-task:t-9", "issue-row-github:o/r#1", "issue-row-github:o/r#2"]);
});

function tableOf(count: number) {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ needs: [], waiting: [], informs: [], tasks: [], goals: [], total: 0 }), { status: 200, headers: { "Content-Type": "application/json" } })));
  const issue = (n: number) => ({ ref: `github:o/r#${n}`, task_id: null, state: "open", depends_on: n === count ? ["github:o/r#1", "github:o/r#2"] : [], refused_reason: null });
  const numbers = Array.from({ length: count }, (_, n) => n + 1);
  // Issue n changed n days into January, so the last issue is the newest; issue 1 has no time.
  const read = (n: number) => ({ ...issue(n), repo: "o/r", title: `Issue ${n}`, card: true, changed_at: n === 1 ? null : `2026-01-${String(n % 28 + 1).padStart(2, "0")}T00:00:00Z` });
  const props = {
    goal: { id: "g-1", status: "met", ended: false, tracker: "github", issues: numbers.map(issue) },
    tasks: {}, open: true, changes: true, followUp: true, status: "met", spend: {}, taskSteps: {}, waiting: null, states: null,
    progress: numbers.map(read), ownTasks: [], refreshed: null, refreshError: null, reload: () => {}, showSpend: () => {},
  } as unknown as GoalTabProps;
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <WorkTab {...props} />
      </MemoryRouter>
    </MantineProvider>,
  );
}

test("the Table has a Last updated column after Waits on, with each row's time, and opens on the newest", async () => {
  tableOf(3);
  fireEvent.click(await screen.findByText("Table"));
  const table = within(await screen.findByTestId("rows-table"));
  const heads = table.getAllByRole("columnheader").map((h) => h.textContent);
  expect(heads.slice(-3, -1)).toEqual(["Waits on", "Last updated"]);
  expect(table.getByRole("columnheader", { name: /Last updated/ }).getAttribute("aria-sort")).toBe("descending");
  const rows = screen.getAllByTestId(/^issue-row-/);
  expect(rows[0].getAttribute("data-testid")).toBe("issue-row-github:o/r#3");
  expect(within(rows[0]).getByText(/2026|ago|Jan/)).toBeTruthy();
});

test("a sort covers every row, past the first 50", async () => {
  tableOf(60);
  fireEvent.click(await screen.findByText("Table"));
  const table = within(await screen.findByTestId("rows-table"));
  expect(screen.getAllByTestId(/^issue-row-/)).toHaveLength(50);
  // Only issue 60 waits on anything, and it is among the 60 rows, not the first 50 shown.
  const waits = () => fireEvent.click(table.getByRole("button", { name: "Waits on" }));
  waits();
  expect(screen.getAllByTestId(/^issue-row-/)[0].getAttribute("data-testid")).toBe("issue-row-github:o/r#60");
  // Pressed again, the one row with waits still leads: the rows with none go last either way.
  waits();
  expect(screen.getAllByTestId(/^issue-row-/)[0].getAttribute("data-testid")).toBe("issue-row-github:o/r#60");
});

test("a row with no time is last when Last updated sorts either way", async () => {
  tableOf(3);
  fireEvent.click(await screen.findByText("Table"));
  const table = within(await screen.findByTestId("rows-table"));
  const last = () => screen.getAllByTestId(/^issue-row-/).at(-1)!.getAttribute("data-testid");
  expect(last()).toBe("issue-row-github:o/r#1");
  fireEvent.click(table.getByRole("button", { name: "Last updated" }));
  expect(last()).toBe("issue-row-github:o/r#1");
});

test("the Table shows a canceled issue as Canceled, as the Board's column does", async () => {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ needs: [], waiting: [], informs: [], tasks: [], goals: [], total: 0 }), { status: 200, headers: { "Content-Type": "application/json" } })));
  const task = {
    id: "t-1", title: "Fix the crash", repo: "o/r", task_type: "code", status: "canceled", external_ref: "github:o/r#8",
    created_at: "2026-11-08T20:00:00Z", updated_at: "2026-11-08T20:50:00Z", run_seconds: 60, pr_url: null,
  };
  const props = {
    goal: { id: "g-1", status: "active", ended: false, tracker: "github", issues: [{ ref: "github:o/r#8", task_id: "t-1", state: "open", depends_on: [], refused_reason: null }] },
    tasks: { "t-1": task }, open: true, changes: true, followUp: true, status: "active",
    progress: [{ ref: "github:o/r#8", task_id: "t-1", state: "open", depends_on: [], refused_reason: null, repo: "o/r", removable: false, card: true, column: "canceled", says: "Canceled", task_status: "canceled" }],
    spend: {}, taskSteps: {}, waiting: null, states: null, refreshed: null, refreshError: null, reload: () => {}, showSpend: () => {},
  } as unknown as GoalTabProps;
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <WorkTab {...props} />
      </MemoryRouter>
    </MantineProvider>,
  );
  fireEvent.click(await screen.findByText("Table"));
  const table = within(await screen.findByTestId("rows-table"));
  expect(table.getByText("Canceled")).toBeTruthy();
});

// A Work tab with n queued issues, #1 the oldest. The goal is active, so it opens on the Board.
function boardOf(n: number, tasks = {}) {
  const progress = Array.from({ length: n }, (_, k) => ({
    ref: `github:o/r#${k + 1}`, task_id: null, state: "open", depends_on: [], refused_reason: null, repo: "o/r", card: true, column: "queued",
    changed_at: new Date(2024, 0, k + 1).toISOString(), opens: { kind: "waiting", why: "Not started", waits_for: [] },
  }));
  return {
    goal: { id: "g-1", status: "active", ended: false, tracker: "github", issues: progress },
    tasks, open: true, changes: true, followUp: true, status: "active", progress, spend: {}, taskSteps: {}, waiting: null, states: null,
    refreshed: null, refreshError: null, reload: () => {}, showSpend: () => {},
  } as unknown as GoalTabProps;
}
function drawWork(props: GoalTabProps) {
  const empty = JSON.stringify({ needs: [], waiting: [], informs: [], tasks: [], goals: [], total: 0 });
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(empty, { status: 200, headers: { "Content-Type": "application/json" } })));
  return render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <WorkTab {...props} />
      </MemoryRouter>
    </MantineProvider>,
  );
}
const showAll = () => screen.queryByRole("button", { name: "Show all" });

test("a Board column of 26 shows 25 cards and Show all; pressing it shows 26 and the link goes", async () => {
  resetCards("g-1");
  drawWork(boardOf(26));
  expect(await screen.findAllByTestId("issue-card")).toHaveLength(25);
  expect(within(screen.getByTestId("column-queued")).getByText("26")).toBeTruthy();
  fireEvent.click(showAll()!);
  expect(screen.getAllByTestId("issue-card")).toHaveLength(26);
  expect(showAll()).toBeNull();
  resetCards("g-1");
});

test("with 25 cards in every column there is no Show all", async () => {
  resetCards("g-1");
  drawWork(boardOf(25));
  expect(await screen.findAllByTestId("issue-card")).toHaveLength(25);
  expect(showAll()).toBeNull();
});

test("Show all is not offered in Table, or while the issues are folded away", async () => {
  resetCards("g-1");
  drawWork(boardOf(26));
  await screen.findAllByTestId("issue-card");
  expect(showAll()).toBeTruthy();
  fireEvent.click(screen.getByText("Table"));
  expect(showAll()).toBeNull();
  fireEvent.click(screen.getByText("Board"));
  expect(showAll()).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: /^Hide the 26 issues/ }));
  expect(showAll()).toBeNull();
});

test("a link to a card past the first 25 shows every card and scrolls to it", async () => {
  resetCards("g-1");
  const props = boardOf(26);
  // The oldest card, #1, is the one left out. A need names it.
  (props.progress as unknown as { need_key?: string }[])[0].need_key = "need-1";
  const need = { key: "need-1", what: "Retry it", ref: "github:o/r#1", action: "retry", asks: "Retry it", title: "", since: "", goal_id: "g-1", goal: "", label: "Retry" };
  const scrolled: (string | undefined)[] = [];
  const spy = vi.spyOn(Element.prototype, "scrollIntoView").mockImplementation(function (this: Element) {
    scrolled.push((this as HTMLElement).dataset.needKey);
  });
  function Page() {
    useTabNeeds("g-1", () => undefined, true);
    return <WorkTab {...props} />;
  }
  const empty = JSON.stringify({ needs: [need], waiting: [], informs: [], tasks: [], goals: [], total: 0 });
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(empty, { status: 200, headers: { "Content-Type": "application/json" } })));
  render(<MantineProvider theme={theme}><MemoryRouter><Page /></MemoryRouter></MantineProvider>);
  expect(await screen.findAllByTestId("issue-card")).toHaveLength(25);
  window.dispatchEvent(new CustomEvent(OPEN_NEED, { detail: { goalId: "g-1", action: "retry", key: "need-1" } }));
  await waitFor(() => expect(scrolled).toContain("need-1"));
  expect(screen.getAllByTestId("issue-card")).toHaveLength(26);
  spy.mockRestore();
  resetCards("g-1");
});
