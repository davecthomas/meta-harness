// Created by the meta-harness in run t-0dc1dc0e11de:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { changed, readNow } from "../../../data";
import { api } from "../../../api";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { useEffect } from "react";
import { afterEach, expect, test, vi } from "vitest";
import { GoalPage } from "../GoalPage";
import { GOAL_TABS, openingTab } from ".";
import { theme } from "../../../theme";

// Each part of the page is stood in for by an element that names it, so a test counts where it is shown.
vi.mock("../AlreadyDone", () => ({ AlreadyDone: () => <div data-testid="part-AlreadyDone" /> }));
vi.mock("../SpecView", () => ({ SpecView: () => <div data-testid="part-SpecView" /> }));
// Narrative and WhatsLeft fetch when they mount, so the times each mounts stand for their fetches.
const mounts = vi.hoisted(() => ({ Narrative: 0, WhatsLeft: 0 }));
vi.mock("../../narratives/Narrative", () => ({
  Narrative: () => {
    useEffect(() => { mounts.Narrative += 1; }, []);
    return <div data-testid="part-Narrative" />;
  },
}));
vi.mock("../WhatsLeft", () => ({
  WhatsLeft: () => {
    useEffect(() => { mounts.WhatsLeft += 1; }, []);
    return <div data-testid="part-WhatsLeft" />;
  },
}));
vi.mock("../Unstick", () => ({ UnstickGoal: () => <div data-testid="part-UnstickGoal" /> }));
vi.mock("../NotReady", () => ({ NotReadyIssues: () => <div data-testid="part-NotReadyIssues" /> }));
vi.mock("../SetAside", () => ({ SetAsideIssues: () => <div data-testid="part-SetAsideIssues" /> }));
vi.mock("../GoalSpend", () => ({ GoalSpend: () => <div data-testid="part-GoalSpend" /> }));
vi.mock("../GoalStanding", () => ({ GoalStanding: () => <div data-testid="part-GoalStanding" /> }));
vi.mock("../GoalPlan", () => ({ ApprovedPlan: () => <div data-testid="part-ApprovedPlan" /> }));
vi.mock("../../plan/PlanPage", () => ({ PlanBody: () => <div data-testid="part-PlanBody" /> }));
vi.mock("../GoalFailures", () => ({ GoalFailures: () => <div data-testid="part-GoalFailures" />, failures: () => [] }));
vi.mock("../PlannerUpdates", async (original) => ({
  ...(await original<typeof import("../PlannerUpdates")>()),
  PlannerUpdates: () => <div data-testid="part-PlannerUpdates" />,
}));
vi.mock("../GoalBoard", async (original) => ({
  ...(await original<typeof import("../GoalBoard")>()),
  GoalBoard: () => <div data-testid="part-GoalBoard" />,
  GoalGraph: () => <div data-testid="part-GoalGraph" />,
  GoalProgress: () => <div data-testid="part-GoalProgress" />,
}));
vi.mock("../budget", async (original) => ({
  ...(await original<typeof import("../budget")>()),
  BudgetAlert: () => <div data-testid="part-BudgetAlert" />,
}));

// The tasks the service answers with; a test changes it to stand for a live update.
let tasksNow: Record<string, unknown>[] = [];

afterEach(() => {
  vi.unstubAllGlobals();
  mounts.Narrative = 0;
  mounts.WhatsLeft = 0;
  tasksNow = [];
  // The tab each goal was left on is kept in the browser: one test's is not the next one's.
  localStorage.clear();
});

function respond(body: unknown) {
  return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
}

const link = { ref: "github:o/r#1", repo: "o/r", state: "open", depends_on: [], refused_reason: null, picked: false };
const progress = { ...link, title: "Issue 1", task_id: null, task_status: null, task_status_reason: null, pr_url: null, pr_state: null, checks: null };

function goal(status: string, more: Record<string, unknown> = {}) {
  return {
    id: "g-1",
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
    started_at: "2026-11-08T20:41:00Z",
    closed_at: ["met", "canceled"].includes(status) ? "2026-11-09T10:00:00Z" : null,
    spec: { name: "spec.md", chars: 10 },
    issues: [link],
    // What the planner serves with the goal (planner/goal_moves.py): whether it is over or being planned.
    ended: ["met", "canceled"].includes(status),
    planning: status === "planning",
    moves: ["met", "canceled"].includes(status) ? ["reopen", "follow_up"] : ["cancel", "change", "follow_up"],
    ...more,
  };
}

// The goal that holds the label's waiting issue, as the planner names it.
let waitingHolder: string | null = null;

// decision: the plan's decision as the planner serves it, when a test names one.
function renderPage(body: Record<string, unknown>, decision?: Record<string, unknown>) {
  vi.stubGlobal("EventSource", class { static CLOSED = 2; addEventListener() {} close() {} });
  vi.stubGlobal("fetch", (url: string) => {
    if (url.startsWith("/v1/tasks")) return respond({ tasks: tasksNow, total: tasksNow.length });
    if (url === "/v1/goals/g-1/issues") return respond({ issues: [progress] });
    if (url.startsWith("/v1/repos/")) return respond({ issues: [{ ref: "github:o/r#9", number: 9, title: "Waiting issue", labels: [], updated_at: "2026-11-08T20:00:00Z", held_by: waitingHolder }] });
    if (url === "/v1/limits") return respond({ max_parallel: 4, max_sandboxes: 8 });
    // The plan as the planner serves it: its decision says whether it is still being decided.
    if (url === "/v1/goals/g-1/plan") {
      const planning = !!body.planning;
      return respond({ ...body, plan: null, approved_at: body.plan_approved_at ?? null, decision: decision ?? { state: planning ? "none" : "approved", says: "", buttons: [], planning } });
    }
    return respond(body);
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
}

// What each tab shows, tab by tab, by the name of the part.
async function partsByTab() {
  await screen.findByRole("tab", { name: "Overview" });
  const found: Record<string, string[]> = {};
  for (const tab of GOAL_TABS) {
    fireEvent.click(screen.getByRole("tab", { name: tab.label }));
    // The Work tab's parts wait for the read of the goal's issues.
    if (tab.id === "work") await screen.findByTestId("part-NotReadyIssues");
    const panel = screen.getByRole("tabpanel");
    const names = Array.from(panel.querySelectorAll("[data-testid]")).map((el) => el.getAttribute("data-testid") ?? "");
    found[tab.id] = names.filter((n) => n.startsWith("part-") || ["goal-budget-line", "goal-settings"].includes(n) || n.startsWith("issue-row-"));
    if (tab.id === "work") await waitFor(() => expect(within(panel).queryByTestId("part-GoalProgress")).toBeTruthy());
  }
  return found;
}

const BASE = ["part-SpecView", "part-WhatsLeft", "part-AlreadyDone", "part-GoalFailures", "part-NotReadyIssues", "part-SetAsideIssues", "part-GoalSpend", "goal-budget-line", "goal-settings"];

function expected(status: string, more: { started?: boolean; approved?: boolean } = {}) {
  const open = !["met", "canceled"].includes(status);
  const parts = [...BASE, "part-GoalProgress", status === "active" ? "part-GoalBoard" : "issue-row-github:o/r#1"];
  if (status !== "planning") parts.push("part-Narrative", "part-PlannerUpdates");
  if (status === "planning") parts.push("part-PlanBody");
  if (more.approved) parts.push("part-ApprovedPlan");
  // An ended goal's issues left open are in What's left, with the button that closes them.
  if (open) parts.push("part-UnstickGoal");
  return parts.sort();
}

const CASES: [string, string, Record<string, unknown>, { approved?: boolean }][] = [
  ["not started", "paused", { started_at: null }, {}],
  ["planning", "planning", {}, {}],
  ["active", "active", { plan_approved_at: "2026-11-08T21:00:00Z", planned: true }, { approved: true }],
  ["paused", "paused", { plan_approved_at: "2026-11-08T21:00:00Z", planned: true }, { approved: true }],
  ["met", "met", { plan_approved_at: "2026-11-08T21:00:00Z", planned: true }, { approved: true }],
  ["canceled", "canceled", {}, {}],
];

test.each(CASES)("a %s goal shows each part of the page once, in one tab", async (_name, status, more, flags) => {
  renderPage(goal(status, more));
  const found = await partsByTab();

  expect(Object.values(found).flat().sort()).toEqual(expected(status, flags));
  // The alerts that need the user stay above the tabs, once, whatever the tab.
  expect(screen.getAllByTestId("part-GoalStanding")).toHaveLength(1);
  expect(screen.getAllByTestId("part-BudgetAlert")).toHaveLength(1);
  expect(within(screen.getByRole("tabpanel")).queryByTestId("part-GoalStanding")).toBeNull();
});

// A goal canceled or paused while it planned never had its plan approved. The planner says so, and the tab shows
// the plan under that sentence through the body a plan being decided uses. It said the goal had no plan.
test.each([
  ["canceled", "was canceled"],
  ["paused", "has not started"],
])("a %s goal whose plan nobody approved shows its plan, never that it has none", async (status, ended) => {
  renderPage(goal(status), { state: "not_approved", says: `This plan was not approved: the goal ${ended}.`, buttons: [], planning: false });
  fireEvent.click(await screen.findByRole("tab", { name: "Plan" }));
  expect(await within(screen.getByRole("tabpanel")).findByTestId("part-PlanBody")).toBeTruthy();
  expect(screen.queryByText("This goal has no plan.")).toBeNull();
});

// Before the plan stage the decision serves the goal's stages as steps. The tab draws them with its sentence.
test("a decision with steps draws each step and its sentence, never that the goal has no plan", async () => {
  const steps = [
    { stage: "review", label: "Review", state: "working", stop: false, task_id: null, pr_url: null },
    { stage: "improve", label: "Improve", state: "next", stop: true, task_id: null, pr_url: null },
  ];
  renderPage(goal("active"), { state: "none", says: "The goal is in review.", buttons: [], planning: false, steps });
  fireEvent.click(await screen.findByRole("tab", { name: "Plan" }));
  expect(await screen.findByTestId("plan-step-review")).toBeTruthy();
  expect(screen.getByTestId("plan-step-improve")).toBeTruthy();
  expect(screen.getByText("The goal is in review.")).toBeTruthy();
  expect(screen.queryByText("This goal has no plan.")).toBeNull();
});

test("a decision with no steps and no plan still says the goal has no plan", async () => {
  renderPage(goal("active"), { state: "none", says: "", buttons: [], planning: false, steps: [] });
  fireEvent.click(await screen.findByRole("tab", { name: "Plan" }));
  expect(await screen.findByText("This goal has no plan.")).toBeTruthy();
});

test("an active goal whose planning flag is true opens on its work, and Overview shows no narrative", async () => {
  renderPage(goal("active", { plan_approved_at: "2026-11-08T21:00:00Z", planned: true, planning: true }));
  await screen.findByRole("tab", { name: "Work" });
  expect(screen.getByRole("tab", { name: "Work" }).getAttribute("aria-selected")).toBe("true");
  fireEvent.click(screen.getByRole("tab", { name: "Overview" }));
  expect(screen.queryByTestId("part-Narrative")).toBeNull();
});

test("a goal in status planning opens on its plan", async () => {
  renderPage(goal("planning"));
  await screen.findByTestId("part-PlanBody");
  expect(screen.getByRole("tab", { name: "Plan" }).getAttribute("aria-selected")).toBe("true");
});

test("the goal is read again once the plan its Plan tab shows moves from planning to approved", async () => {
  // 2026-12-20: after Approve and start the page kept saying Planning, with Plan in bold, until a reload. The approval
  // outlasted its send's wait, and the part that followed it went as the plan read approved, before it read the goal.
  const shown = goal("planning");
  renderPage(shown);
  await screen.findByTestId("part-PlanBody");
  const served = globalThis.fetch;
  const reads: string[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    reads.push(url.split("?")[0]);
    return served(url, init);
  });

  // The approval ended: the plan, read on its pace while tasks are created, now says so.
  Object.assign(shown, { status: "active", planning: false, plan_approved_at: "2026-11-08T21:00:00Z" });
  await act(() => readNow(api.goalPlan("g-1")));

  await screen.findByTestId("part-ApprovedPlan");
  await waitFor(() => expect(reads).toEqual(expect.arrayContaining(["/v1/goals/g-1", "/v1/tasks"])));
});

test("a goal not started lists its label's waiting issues once, in the Work tab", async () => {
  renderPage(goal("paused", { started_at: null }));
  await screen.findByRole("tab", { name: "Overview" });
  expect(within(screen.getByRole("tabpanel")).queryByText("Waiting issue")).toBeNull();
  fireEvent.click(screen.getByRole("tab", { name: "Work" }));
  expect(await screen.findAllByText("Waiting issue")).toHaveLength(1);
});

test("a waiting issue a System health goal holds names it in words, with no link to a goal page", async () => {
  waitingHolder = "system";
  try {
    renderPage(goal("paused", { started_at: null }));
    await screen.findByRole("tab", { name: "Overview" });
    fireEvent.click(screen.getByRole("tab", { name: "Work" }));
    const cell = await screen.findByText("a System health goal");
    expect(cell.closest("a")).toBeNull();
    expect(document.querySelector('a[href="/goals/system"]')).toBeNull();
  } finally {
    waitingHolder = null;
  }
});

test("the registry lists the five tabs in order, and the page opens on the one the status names", () => {
  expect(GOAL_TABS.map((t) => [t.id, t.label])).toEqual([
    ["overview", "Overview"],
    ["plan", "Plan"],
    ["work", "Work"],
    ["spend", "Spend"],
    ["settings", "Settings"],
  ]);
  expect(["planning", "active", "paused", "met", "canceled", "stalled"].map((s) => openingTab(s))).toEqual(["plan", "work", "overview", "overview", "overview", "overview"]);
});

test("a tab added to the registry renders", async () => {
  const added = { id: "extra", label: "Extra", says: "Extra.", phrases: [], component: () => <p>Added tab body</p> };
  GOAL_TABS.push(added);
  try {
    renderPage(goal("paused"));
    fireEvent.click(await screen.findByRole("tab", { name: "Extra" }));
    expect(await screen.findByText("Added tab body")).toBeTruthy();
  } finally {
    GOAL_TABS.splice(GOAL_TABS.indexOf(added), 1);
  }
});

const task = (status: string) => ({ id: "t-1", title: "Task one", status, goal_id: "g-1", repo: "o/r", external_ref: "github:o/r#1", task_type: "fix", status_reason: null, cancel_requested: false, pr_url: null });

test("a live update for a task changes the Work tab while Overview is selected", async () => {
  tasksNow = [task("running")];
  renderPage(goal("paused", { issues: [{ ...link, task_id: "t-1" }] }));
  await screen.findByRole("tab", { name: "Overview" });
  await waitFor(() => expect(document.querySelector("[data-status=running]")).toBeTruthy());
  tasksNow = [task("merged")];
  await act(() => changed({ kinds: ["task"], goal: "g-1" }));
  await waitFor(() => expect(document.querySelector("[data-status=merged]")).toBeTruthy());
  expect(screen.getByRole("tab", { name: "Overview" }).getAttribute("aria-selected")).toBe("true");
});

test("the chosen view survives a switch away and back", async () => {
  renderPage(goal("paused"));
  await screen.findByRole("tab", { name: "Overview" });
  fireEvent.click(screen.getByRole("tab", { name: "Work" }));
  fireEvent.click(await screen.findByText("Graph"));
  fireEvent.click(screen.getByRole("tab", { name: "Settings" }));
  fireEvent.click(screen.getByRole("tab", { name: "Work" }));
  expect((within(screen.getByRole("tabpanel")).getByRole("radio", { name: "Graph" }) as HTMLInputElement).checked).toBe(true);
});

test("Narrative and WhatsLeft mount, and so fetch, once across several tab changes", async () => {
  renderPage(goal("paused"));
  await screen.findByRole("tab", { name: "Overview" });
  for (const name of ["Work", "Overview", "Spend", "Overview", "Plan", "Overview"]) fireEvent.click(screen.getByRole("tab", { name }));
  expect(mounts).toEqual({ Narrative: 1, WhatsLeft: 1 });
});

test("arrow keys move focus between tabs, and the roles and labels are present", async () => {
  renderPage(goal("paused"));
  const first = await screen.findByRole("tab", { name: "Overview" });
  expect(screen.getByRole("tablist", { name: "Goal sections" })).toBeTruthy();
  expect(screen.getAllByRole("tab")).toHaveLength(GOAL_TABS.length);
  expect(screen.getByRole("tabpanel").getAttribute("aria-labelledby")).toBe(first.id);
  first.focus();
  fireEvent.keyDown(first, { key: "ArrowRight" });
  expect(document.activeElement).toBe(screen.getByRole("tab", { name: "Plan" }));
  // Moving focus does not select; Enter or Space presses the button, which does.
  expect(first.getAttribute("aria-selected")).toBe("true");
  fireEvent.keyDown(document.activeElement!, { key: "ArrowLeft" });
  expect(document.activeElement).toBe(first);
});

test("the tab bar sits in a box that scrolls sideways at phone width, and the page does not", async () => {
  renderPage(goal("paused"));
  const list = await screen.findByRole("tablist");
  // components/SideScroll.css scrolls the box below sm. At sm and wider the bar keeps its own nowrap scroll.
  expect(list.parentElement!.classList.contains("mh-side-scroll")).toBe(true);
  expect(list.classList.contains("mh-tab-scroll")).toBe(true);
  expect(list.style.overflowX).toBe("auto");
  expect(list.style.flexWrap).toBe("nowrap");
});

test("About this goal comes first in the Overview, and the Settings tab shows none of its rows", async () => {
  renderPage(goal("active", { plan_approved_at: "2026-11-08T21:00:00Z", planned: true }));
  await screen.findByRole("tab", { name: "Overview" });
  fireEvent.click(screen.getByRole("tab", { name: "Overview" }));
  const panel = screen.getByRole("tabpanel");
  expect(panel.firstElementChild?.getAttribute("data-testid")).toBe("goal-summary");
  const rows = ["Repos", "Issues from", "How much Muxxy does without asking", "Budget", "Started"];
  for (const row of rows) expect(within(panel).getAllByText(row).length).toBeGreaterThan(0);
  fireEvent.click(screen.getByRole("tab", { name: "Settings" }));
  const settings = screen.getByTestId("goal-settings");
  for (const row of [...rows, "Where its issues come from", "Issue tracker", "Label"]) expect(within(settings).queryByText(row)).toBeNull();
  for (const row of ["Priority", "Parallel tasks", "Created"]) expect(within(settings).getAllByText(row).length).toBeGreaterThan(0);
});

test("Settings shows Priority and Parallel tasks as values with a pencil to step 4, and no input", async () => {
  renderPage(goal("active", { plan_approved_at: "2026-11-08T21:00:00Z", planned: true }));
  fireEvent.click(await screen.findByRole("tab", { name: "Settings" }));
  const settings = screen.getByTestId("goal-settings");
  for (const [what, field] of [["priority", "priority"], ["parallel tasks", "parallel"]]) {
    expect(within(settings).getByRole("link", { name: `Change ${what}` }).getAttribute("href")).toBe(`/goals/g-1/change?step=4&field=${field}`);
  }
  expect(within(settings).queryByLabelText("Priority")).toBeNull();
  expect(within(settings).queryByRole("button", { name: "Edit priority" })).toBeNull();
  expect(within(settings).queryByRole("button", { name: "Edit parallel tasks" })).toBeNull();
});

test("the no_repo_found need marks the Overview tab, not Settings", () => {
  const needing = (id: string) => GOAL_TABS.find((t) => t.id === id)?.needs ?? [];
  expect(needing("overview")).toContain("no_repo_found");
  expect(needing("settings")).not.toContain("no_repo_found");
  expect(GOAL_TABS.find((t) => t.id === "overview")?.needAt).toBe("goal-repos");
});
