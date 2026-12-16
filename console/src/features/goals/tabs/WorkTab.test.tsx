// Created by the meta-harness in run t-e507d448f926:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { WorkTab } from "./WorkTab";
import type { GoalTabProps } from "./types";
import { theme } from "../../../theme";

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
    open: true,
    status: "met",
    progress: null,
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
  expect(heads).toEqual(["Task", "Issue state", "Status", "Pull request", "Running time", "Waits on", ""]);
  expect(table.getByText("1h 02m 00s")).toBeTruthy();
  expect(table.getByTestId("waits-on").textContent).toContain("#7");
  expect(table.getByRole("button", { name: /Remove/ })).toBeTruthy();
  expect(table.queryByText("Remove from goal", { selector: "a, button" })).toBeNull();
});

test("a running issue's row has no Remove button", async () => {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ needs: [], waiting: [], informs: [], tasks: [], goals: [], total: 0 }), { status: 200, headers: { "Content-Type": "application/json" } })));
  const task = {
    id: "t-1", title: "Fix the crash", repo: "o/r", task_type: "code", status: "running", external_ref: "github:o/r#8",
    created_at: "2026-11-08T20:00:00Z", updated_at: "2026-11-08T20:50:00Z", run_seconds: 60, pr_url: null,
  };
  const props = {
    goal: { id: "g-1", status: "active", ended: false, tracker: "github", issues: [{ ref: "github:o/r#8", task_id: "t-1", state: "open", depends_on: [], refused_reason: null }] },
    tasks: { "t-1": task }, open: true, status: "active", progress: null, spend: {}, taskSteps: {}, waiting: null, states: null,
    refreshed: null, refreshError: null, reload: () => {}, showSpend: () => {},
  } as unknown as GoalTabProps;
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <WorkTab {...props} />
      </MemoryRouter>
    </MantineProvider>,
  );
  await screen.findByTestId("rows-table");
  expect(screen.queryByRole("button", { name: /Remove/ })).toBeNull();
});

test("an active watching goal with no issue says what it watches and that none is open", async () => {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ needs: [], waiting: [], informs: [], tasks: [], goals: [], total: 0 }), { status: 200, headers: { "Content-Type": "application/json" } })));
  const props = {
    goal: { id: "g-1", status: "active", ended: false, tracker: "github", label: "mh:fix", planning: false, watch: { repos: [], since: "2026-11-01T10:00:00Z", stopped_at: null, read_at: "2026-11-01T10:00:10Z", last: null }, issues: [] },
    tasks: {}, open: true, status: "active", progress: [], spend: {}, taskSteps: {}, waiting: null, states: null,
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
  const props = {
    goal: { id: "g-1", status: "active", ended: false, tracker: "github", issues: [{ ref: "github:o/r#8", task_id: null, state: "open", depends_on: [], refused_reason: null, repo_reason: "It holds the API." }] },
    tasks: {}, open: true, status: "active", progress: null, spend: {}, taskSteps: {}, waiting: null, states: null,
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
    tasks: {}, open: true, status: "not_started", progress: null, spend: {}, taskSteps: {}, waiting: null, states: null,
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
    tasks: {}, open: true, status: "planning", progress: null, spend: {}, taskSteps: {}, waiting: [], states: null,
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

test("in the Table an issue with no task opens the waiting panel with its reason", async () => {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ needs: [], waiting: [], informs: [], tasks: [], goals: [], total: 0 }), { status: 200, headers: { "Content-Type": "application/json" } })));
  const issue = { ref: "github:o/r#8", task_id: null, state: "open", depends_on: [], refused_reason: null };
  const props = {
    goal: { id: "g-1", status: "met", ended: false, tracker: "github", issues: [issue] },
    tasks: {}, open: true, status: "met", spend: {}, taskSteps: {}, waiting: null, states: null,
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
