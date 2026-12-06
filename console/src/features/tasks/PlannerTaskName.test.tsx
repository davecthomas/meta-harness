import { render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { TaskPage } from "./TaskPage";

afterEach(() => vi.unstubAllGlobals());

const BASE = {
  id: "t", repo: "o/r", status: "running", pr_url: null, depends_on: [], goal_id: null, status_reason: null,
  acceptance_checks: [], created_at: "2026-11-29T22:00:00Z", updated_at: "2026-11-29T22:01:00Z",
};

function show(task: Record<string, unknown>) {
  vi.stubGlobal("EventSource", class { static CLOSED = 2; addEventListener() {} close() {} });
  vi.stubGlobal("fetch", (url: string) => {
    const body = url === "/v1/tasks/t" ? task : url.startsWith("/v1/events") ? { events: [], latest_position: 0 } : { base: "", ticket: null, rounds: [], events: [] };
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/tasks/t"]}>
        <Routes><Route path="/tasks/:taskId" element={<TaskPage />} /></Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
}

test("a goal's planning run is titled the planner task, and says what it does", async () => {
  show({ ...BASE, task_type: "plan", name: "Watch label for issues", title: "Plan: Watch a label", external_ref: "plan:g-1:1:0" });
  expect(await screen.findByRole("heading", { name: "Planner task" })).toBeTruthy();
  expect(screen.getByTestId("planner-task-says").textContent).toContain("writes the plan for its goal");
  expect(screen.getByText("Plan: Watch a label")).toBeTruthy();
  // It works for its goal, so its facts have no Issue row and its own ref is not shown.
  expect(screen.queryByText("Issue")).toBeNull();
  expect(screen.queryByText("plan:g-1:1:0")).toBeNull();
});

test("a plan's review is titled the plan review task", async () => {
  show({ ...BASE, task_type: "plan", title: "Review the plan: Watch a label", external_ref: "plan-review:g-1:2" });
  expect(await screen.findByRole("heading", { name: "Plan review task" })).toBeTruthy();
  expect(screen.getByTestId("planner-task-says").textContent).toContain("reviews its goal's plan");
});

test("any other task keeps its own name", async () => {
  show({ ...BASE, task_type: "bug", name: "Fix the crash", title: "Fix the crash on save", external_ref: "github:o/r#7" });
  expect(await screen.findByRole("heading", { name: "Fix the crash" })).toBeTruthy();
  expect(screen.queryByTestId("planner-task-says")).toBeNull();
});
