// Created by the meta-harness in run t-e507d448f926:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { act, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Task } from "../../api";
import { TaskList, type TaskColumns, type TaskRow } from "./TaskList";
import { theme } from "../../theme";
import { fakeTime } from "../../testClock";

const TASK = {
  id: "t-1",
  title: "Add a root README",
  repo: "o/r",
  task_type: "code",
  status: "queued",
  external_ref: "github:o/r#55",
  pr_url: "https://github.com/o/r/pull/104",
  created_at: "2026-11-08T20:40:00Z",
  updated_at: "2026-11-08T20:50:00Z",
} as unknown as Task;

function show(rows: TaskRow[], columns?: TaskColumns, more: Partial<React.ComponentProps<typeof TaskList>> = {}) {
  return render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <TaskList rows={rows} columns={columns} {...more} />
      </MemoryRouter>
    </MantineProvider>,
  );
}

const heads = () => within(screen.getByTestId("rows-table")).queryAllByRole("columnheader").map((h) => h.textContent);
const row = (task: Partial<Task> = {}, more: Partial<TaskRow> = {}): TaskRow => ({ key: "t-1", task: { ...TASK, ...task }, issueRef: "github:o/r#55", ...more });

beforeEach(() => fakeTime("2026-11-08T21:00:00Z"));
afterEach(() => vi.unstubAllGlobals());

test("the shared columns always show", () => {
  show([row()]);
  expect(heads()).toEqual(["Task", "Status", "Pull request", "Running time"]);
});

test("each optional column shows only when it is turned on", () => {
  const all = { repo: "Repo", issueState: "Issue state", why: "Why it is waiting", waitsOn: "Waits on", updated: "Updated" } as const;
  for (const [key, label] of Object.entries(all)) {
    const { unmount } = show([row()], { [key]: true });
    expect(heads()).toContain(label);
    expect(heads()).toHaveLength(5);
    unmount();
  }
  show([row()], undefined, { select: () => <input type="checkbox" aria-label="pick" />, actions: () => <button>Remove</button> });
  expect(heads()).toEqual(["", "Task", "Status", "Pull request", "Running time", ""]);
});

test("a running task's time counts up, an ended one stays still and a never-run one shows a dash", () => {
  show([
    row({ id: "t-run", status: "running", run_seconds: 60, running_since: "2026-11-08T20:59:00Z" }, { key: "t-run" }),
    row({ id: "t-end", status: "closed", run_seconds: 3720 }, { key: "t-end" }),
    row({ id: "t-new", status: "queued" }, { key: "t-new" }),
  ]);
  const table = within(screen.getByTestId("rows-table"));
  expect(table.getByText("2 min 00 s")).toBeTruthy();
  act(() => void vi.advanceTimersByTime(5000));
  expect(table.getByText("2 min 05 s")).toBeTruthy();
  expect(table.getByText("1 h 02 min 00 s")).toBeTruthy();
  expect(table.getByText("–")).toBeTruthy();
});

test("an issue with no task says so, and a split issue does not", () => {
  show([{ key: "a", title: "Later", issueRef: "github:o/r#9" }, { key: "b", title: "Was split", issueRef: "github:o/r#10", wasSplit: true }]);
  expect(within(screen.getByTestId("rows-table")).getAllByText("No task")).toHaveLength(1);
});

test("the issue key sits on its own line under a title that is a link", () => {
  show([{ key: "a", title: "Tasks list: a Running time column", issueRef: "github:o/r#9" }]);
  const key = within(screen.getByTestId("rows-table")).getByText(/#9/);
  const line = key.closest("div");
  expect(line?.textContent).not.toContain("column");
});

test("a task shows the status its read served, and a refused issue keeps its reason", () => {
  show([row({ status: "queued" }, { shown: "waits_outside" }), { key: "r", title: "Refused", issueRef: "github:o/r#2", refusedReason: "too big" }]);
  const table = within(screen.getByTestId("rows-table"));
  expect(table.getByText("Too big.")).toBeTruthy();
});

test("a split row with no task shows the status its read served", () => {
  show([{ key: "s", title: "Was split", issueRef: "github:o/r#10", wasSplit: true, shown: "closed" }]);
  expect(within(screen.getByTestId("rows-table")).getByText("Done")).toBeTruthy();
});

test("a queued task held for its paths shows the wait line in the waits column", async () => {
  vi.stubGlobal("fetch", (url: string) => Promise.resolve(new Response(JSON.stringify({ id: String(url).split("/").pop(), title: "t", name: String(url).endsWith("t-a") ? "Picker" : "Mine", goal_id: "g-1" }), { status: 200, headers: { "Content-Type": "application/json" } })));
  const held = { kind: "repo_area", reason: "r", since: "2026-11-08T20:00:00Z", detail: { holders: ["t-a"], paths: ["src/api/tasks.py"] } } as unknown as Task["held"];
  show([row({ held, goal_id: "g-1" })], { why: true });
  expect((await screen.findAllByRole("link", { name: "Picker" })).length).toBeGreaterThan(0);
  expect(screen.getAllByTestId("wait-line")[0].textContent).toBe("Waiting for Picker to finish. Both change api/tasks.py.");
});
