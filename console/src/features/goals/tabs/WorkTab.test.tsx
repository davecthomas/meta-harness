// Created by the meta-harness in run t-e507d448f926:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { render, screen, within } from "@testing-library/react";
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
    id: "t-1", title: "Fix the crash", repo: "o/r", task_type: "code", status: "closed", external_ref: "github:o/r#8",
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
});
