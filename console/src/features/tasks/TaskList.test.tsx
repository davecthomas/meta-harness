// Created by the meta-harness in run t-e507d448f926:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { act, fireEvent, render, screen, within } from "@testing-library/react";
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
  const all = { repo: "Repo", issueState: "Issue state", why: "Why it is waiting", owner: "Goal's owner", inSandbox: "In its task sandbox", waitsOn: "Waits on", updated: "Last updated" } as const;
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

test("the time in its task sandbox counts up for a task whose runs are not counted yet", () => {
  show([row({}, { owner: "Ada", sandboxSince: "2026-11-08T20:58:30Z" })], { owner: true, inSandbox: true });
  const table = within(screen.getByTestId("rows-table"));
  expect(table.getByText("Ada")).toBeTruthy();
  expect(table.getByText("1 min 30 s")).toBeTruthy();
  act(() => void vi.advanceTimersByTime(5000));
  expect(table.getByText("1 min 35 s")).toBeTruthy();
});

test("a page is told which row the pointer or the keyboard is on, and when it leaves", () => {
  const told: (string | null)[] = [];
  show([row(), row({ id: "t-2" }, { key: "t-2" })], undefined, { onPoint: (r) => told.push(r?.key ?? null) });
  const second = within(screen.getByTestId("rows-table")).getAllByRole("link", { name: "Open task Add a root README" })[1];
  fireEvent.mouseEnter(second);
  fireEvent.mouseLeave(second);
  fireEvent.focus(second);
  fireEvent.blur(second);
  expect(told).toEqual(["t-2", null, "t-2", null]);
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

// Four tasks that differ in every column; the sort tests press a heading and read the titles in order.
const SORTABLE: TaskRow[] = [
  row({ id: "a", title: "banana", status: "running", stage: "running", pr_url: "https://github.com/o/r/pull/20", run_seconds: 100, status_changed_at: "2026-11-08T10:00:00Z" }, { key: "a", issueState: "open", dependsOn: ["x#1"] }),
  row({ id: "b", title: "Apple", status: "queued", stage: "queued", pr_url: "https://github.com/o/r/pull/3", run_seconds: 900, status_changed_at: "2026-11-08T12:00:00Z" }, { key: "b", issueState: "closed", dependsOn: ["x#1", "x#2"] }),
  row({ id: "c", title: "cherry", status: "ready", stage: "review", pr_url: "https://github.com/o/r/pull/100", run_seconds: 5, status_changed_at: "2026-11-08T11:00:00Z" }, { key: "c", issueState: "open", dependsOn: [] }),
  // Nothing in the sorted columns: no pull request, no run, no state, no waits, no time.
  row({ id: "d", title: "date", status: "closed", stage: "done", pr_url: null, run_seconds: 0 }, { key: "d", dependsOn: [] }),
];
const ALL = { issueState: true, waitsOn: true, updated: true } as const;
const order = () => within(screen.getByTestId("rows-table")).getAllByRole("link").filter((l) => l.getAttribute("href")?.startsWith("/tasks/")).map((l) => l.textContent);
const press = (name: string) => fireEvent.click(within(screen.getByTestId("rows-table")).getByRole("button", { name }));

test("a sorting list opens newest change first and marks its heading", () => {
  show(SORTABLE, ALL, { sort: true });
  expect(order()).toEqual(["Apple", "cherry", "banana", "date"]);
  expect(screen.getByRole("columnheader", { name: /Last updated/ }).getAttribute("aria-sort")).toBe("descending");
  expect(screen.getByRole("columnheader", { name: /Task/ }).getAttribute("aria-sort")).toBe("none");
  expect(screen.getAllByText(/ago|2026|Nov/).length).toBeGreaterThan(0);
});

test.each([
  ["Task", ["Apple", "banana", "cherry", "date"], ["date", "cherry", "banana", "Apple"]],
  ["Status", ["Apple", "banana", "cherry", "date"], ["date", "cherry", "banana", "Apple"]],
  ["Pull request", ["cherry", "banana", "Apple", "date"], ["Apple", "banana", "cherry", "date"]],
  ["Running time", ["Apple", "banana", "cherry", "date"], ["cherry", "banana", "Apple", "date"]],
  ["Waits on", ["Apple", "banana", "cherry", "date"], ["banana", "Apple", "cherry", "date"]],
  ["Last updated", ["Apple", "cherry", "banana", "date"], ["banana", "cherry", "Apple", "date"]],
])("pressing %s sorts by it, and pressing it again reverses it", (name, first, second) => {
  show(SORTABLE, ALL, { sort: true });
  // Last updated is the opening sort, so its first press reverses it.
  if (name === "Last updated") {
    press(name);
    expect(order()).toEqual(second);
    press(name);
    expect(order()).toEqual(first);
    return;
  }
  press(name);
  expect(order()).toEqual(first);
  press(name);
  expect(order()).toEqual(second);
});

test("Issue state sorts A to Z, and a row with no state is last either way", () => {
  show(SORTABLE, ALL, { sort: true });
  press("Issue state");
  expect(order()).toEqual(["Apple", "cherry", "banana", "date"]);
  press("Issue state");
  expect(order().at(-1)).toBe("date");
  expect(order().slice(0, 3)).toEqual(["cherry", "banana", "Apple"]);
});

test("a task whose stage changes keeps its place and shows the new stage", () => {
  const view = (rows: TaskRow[]) => (
    <MantineProvider theme={theme}><MemoryRouter><TaskList rows={rows} sort /></MemoryRouter></MantineProvider>
  );
  const { rerender } = render(view(SORTABLE));
  const before = order();
  const moved = SORTABLE.map((r) => (r.key === "b" ? { ...r, task: { ...r.task!, status: "merged", stage: "done" as const } } : r));
  rerender(view(moved));
  expect(order()).toEqual(before);
  const apple = within(screen.getByTestId("rows-table")).getByText("Apple").closest("tr")!;
  expect(apple.querySelector("[data-status]")?.getAttribute("data-status")).toBe("merged");
});

test("a running task's clock does not move its row", () => {
  const rows = [
    row({ id: "r", title: "runner", status: "running", stage: "running", run_seconds: 10, running_since: "2026-11-08T20:59:00Z", status_changed_at: "2026-11-08T09:00:00Z" }, { key: "r" }),
    row({ id: "s", title: "still", status: "closed", stage: "done", run_seconds: 3000, status_changed_at: "2026-11-08T08:00:00Z" }, { key: "s" }),
  ];
  show(rows, undefined, { sort: true });
  press("Running time");
  const before = order();
  act(() => { vi.advanceTimersByTime(10 * 60 * 1000); });
  expect(order()).toEqual(before);
});
