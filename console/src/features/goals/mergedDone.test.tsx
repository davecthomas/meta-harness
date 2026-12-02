// Created by the meta-harness in run t-264396dc6ea6:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { expect, test } from "vitest";
import type { IssueProgress } from "../../api";
import { theme } from "../../theme";
import { GoalProgress, columnOf, layout, needOf } from "./GoalBoard";
import type { ServerNeed } from "../overview/needsYou";
import { fixable } from "./FixIssue";
import { finished } from "./splits";

const ref = (n: number) => `github:o/r#${n}`;
const PR = "https://github.com/o/r/pull/9";

function issue(n: number, fields: Partial<IssueProgress> = {}): IssueProgress {
  return {
    ref: ref(n), title: `Issue ${n}`, repo: "o/r", state: "open", depends_on: [], refused_reason: null, task_id: `t-${n}`,
    task_status: "running", task_status_reason: null, pr_url: PR, pr_state: "merged", checks: null, ...fields,
  };
}

const column = (one: IssueProgress, all: IssueProgress[] = [one]) => columnOf(one, new Map(all.map((i) => [i.ref, i])));
// What the list of needs asks about task t-1.
const NEED: ServerNeed = { key: "k", what: "Raise the budget", ref: "", task_id: "t-1", action: "raise_budget", asks: "Raise the budget", title: "", since: "", goal_id: "g-1", goal: "", label: "" };
const failedChecks = { head_sha: "a", state: "failed" as const, failed: ["deploy"] };

// Board and Graph read layout(); the progress bar and the count read it too.
function counted(issues: IssueProgress[]): string {
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <GoalProgress issues={issues} spend={{}} budget={null} />
      </MemoryRouter>
    </MantineProvider>,
  );
  return screen.getByText(/issues done/).textContent ?? "";
}

test("a task still running after its pull request merged stays in Running, whether its issue is open or closed, until it ends", () => {
  for (const state of ["open", "closed"] as const) {
    const one = issue(1, { state });
    expect(column(one)).toBe("running");
    expect(layout([one]).column.get(one.ref)).toBe("running");
    expect(finished(one)).toBe(false);
    expect(column({ ...one, task_status: "closed" })).toBe("done");
  }
  expect(counted([issue(1, { state: "closed" })])).toBe("0 of 1 issues done");
});

test("the count and the bar move when the task ends", () => {
  expect(counted([issue(1, { task_status: "closed" }), issue(2)])).toBe("1 of 2 issues done");
});

test("checks after the merge: passing or fixing stays Running, and a failed task has stopped", () => {
  expect(column(issue(1, { checks: { head_sha: "a", state: "passed", failed: [] } }))).toBe("running");
  expect(column(issue(1, { checks: failedChecks }))).toBe("running");
  expect(column(issue(1, { task_status: "failed", checks: failedChecks }))).toBe("stopped");
  expect(column(issue(1, { task_status: "failed" }))).toBe("stopped");
});

test("a merged issue is in Needs attention only when the list of needs asks, and one a person took over stays in Running", () => {
  const one = issue(1, { task_waiting_on: "budget" });
  expect(column(one)).toBe("running");
  expect(columnOf(one, new Map([[one.ref, one]]), new Set(), undefined, needOf([NEED]))).toBe("attention");
  expect(column(issue(1, { task_status: "review_unresolved" }))).toBe("stopped");
  expect(column(issue(1, { task_status: "taken_over" }))).toBe("running");
});

test("an issue with no task is Done when it is closed or its pull request merged", () => {
  const none = { task_id: null, task_status: null };
  expect(column(issue(1, { ...none, state: "closed", pr_url: null, pr_state: null }))).toBe("done");
  expect(column(issue(1, { ...none }))).toBe("done");
  expect(column(issue(1, { ...none, pr_state: "open" }))).toBe("review");
});

test("a split issue is not Done while a task of its new issues is still working after the merge", () => {
  const split = issue(1, { task_id: null, task_status: null, pr_url: null, pr_state: null, split_into: [ref(11), ref(12)], was_split: true, replaced: true });
  const working = [split, issue(11), issue(12, { task_status: "closed" })];
  expect(column(split, working)).toBe("running");
  const ended = [split, issue(11, { task_status: "closed" }), issue(12, { task_status: "closed" })];
  expect(column(split, ended)).toBe("done");
});

test("a task canceled because its issue was closed elsewhere is Done, and the count agrees", () => {
  const one = issue(1, { state: "closed", task_status: "canceled", pr_url: null, pr_state: null });
  expect(finished(one)).toBe(true);
  expect(column(one)).toBe("done");
  expect(layout([one]).column.get(one.ref)).toBe("done");
  expect(counted([one, issue(2)])).toBe("1 of 2 issues done");
});

test("a pull request merged by hand after its task failed or was canceled is not Done: it has stopped", () => {
  for (const task_status of ["failed", "canceled"]) {
    const one = issue(1, { task_status });
    expect(finished(one)).toBe(false);
    expect(column(one)).toBe("stopped");
  }
});

test("Fix with AI is offered before the pull request merges and not after", () => {
  const marked = { missing: ["paths" as const] };
  expect(fixable({ ...issue(1, { pr_state: "open" }), ...marked })).toBe(true);
  expect(fixable({ ...issue(1), ...marked })).toBe(false);
});
