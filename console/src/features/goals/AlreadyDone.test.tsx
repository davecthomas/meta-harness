import { fireEvent, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import type { IssueProgress } from "../../api";
import { theme } from "../../theme";
import { AlreadyDone, found } from "./AlreadyDone";
import type { GoalPlan } from "./api";

afterEach(() => vi.unstubAllGlobals());

// The planner serves each decision's kind apart from its words (planner/plans.py OPENINGS), so the writing pass can
// reword them: the panel reads the kind, never the words.
const PLAN = {
  version: 1,
  drafts: [],
  items: [
    { ref: "github:o/a#4", decision: "leave_out", kind: "already_done", reason: "src/export.py has the endpoint, from commit 1a2b3c.", depends_on: [], replaced_by: [] },
    { ref: "github:o/a#5", decision: "leave_out", kind: "same_work", reason: "github:o/a#4, which is kept.", depends_on: [], replaced_by: [] },
    { ref: "github:o/a#6", decision: "leave_out", kind: "", reason: "Not this goal's work.", depends_on: [], replaced_by: [] },
    { ref: "github:o/a#7", decision: "keep", kind: "", reason: "Runs as written.", depends_on: [], replaced_by: [] },
    // Words that read like a kind are only words: what the pass wrote is never taken for one.
    { ref: "github:o/a#8", decision: "leave_out", kind: "", reason: "Already done, in a way.", depends_on: [], replaced_by: [] },
    // A kind on an issue the plan runs says nothing of where its work is.
    { ref: "github:o/a#9", decision: "keep", kind: "already_done", reason: "Ran before.", depends_on: [], replaced_by: [] },
  ],
  issues: [{ ref: "github:o/a#4", repo: "o/a", title: "Add the export endpoint" }],
  gaps: ["Already done: the CSV writer is in src/csv.py.", "Nothing covers the audit log."],
} as unknown as NonNullable<GoalPlan["plan"]>;

// The goal's issues as the planner serves them: already_done says where the work is, for a task a check closed.
const issue = (task_id: string, already_done: string | null, title = "Add a button"): IssueProgress =>
  ({ ref: `github:o/a#${task_id}`, task_id, title, already_done }) as unknown as IssueProgress;
const TASKS = [
  issue("t-1", "app.tsx has the button, from pull request #5."),
  issue("t-2", null),
  issue("t-3", null),
];

test("the work a goal did not need to build is what the plan left out as done, and tasks a check closed", () => {
  const items = found(PLAN, TASKS);
  expect(items.map((i) => [i.by, i.ref || i.taskId, i.where])).toEqual([
    ["plan", "github:o/a#4", "src/export.py has the endpoint, from commit 1a2b3c."],
    ["plan", "github:o/a#5", "Same work as github:o/a#4, which is kept."],
    ["plan", "", "the CSV writer is in src/csv.py."],
    ["task", "t-1", "app.tsx has the button, from pull request #5."],
  ]);
  expect(found(null, [])).toEqual([]);
});

function show(plan: unknown, tasks: IssueProgress[]) {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ goal_id: "g-1", status: "active", plan }), { status: 200, headers: { "Content-Type": "application/json" } })));
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <AlreadyDone goalId="g-1" issues={tasks} />
      </MemoryRouter>
    </MantineProvider>,
  );
}

test("the goal's page counts it in one line, and lists each with where the work is", async () => {
  show(PLAN, TASKS);

  const toggle = await screen.findByRole("button", { name: "Work that was already done" });
  expect(screen.getByTestId("already-done").textContent).toContain("4 pieces of work were already done");
  expect(screen.getByTestId("already-done").textContent).toContain("3 found by the plan, 1 by a task's check.");
  expect(screen.queryByTestId("already-done-list")).toBeNull();

  fireEvent.click(toggle);
  const list = screen.getByTestId("already-done-list").textContent ?? "";
  expect(list).toContain("Add the export endpoint");
  expect(list).toContain("src/export.py has the endpoint, from commit 1a2b3c.");
  expect(list).toContain("Left out of the plan, so no task ran.");
  expect(screen.getByRole("link", { name: "Add a button" }).getAttribute("href")).toBe("/tasks/t-1");
  expect(list).toContain("a second model confirmed the work is already in the repo");
});

test("a finding offers no button to change it: only the toggle is a button", async () => {
  show(PLAN, TASKS);
  fireEvent.click(await screen.findByRole("button", { name: "Work that was already done" }));
  expect(screen.getAllByRole("button").map((b) => b.getAttribute("aria-label"))).toEqual(["Work that was already done"]);
  expect(screen.queryByRole("button", { name: /change it/i })).toBeNull();
});

test("a goal with nothing already done shows nothing", async () => {
  show(null, [issue("t-2", null)]);
  await new Promise((resolve) => setTimeout(resolve, 20));
  expect(screen.queryByTestId("already-done")).toBeNull();
});
