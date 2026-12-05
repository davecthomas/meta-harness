import { expect, test } from "vitest";
import type { Task } from "../../api";
import { withTasks } from "./issueTasks";

const task = (id: string, ref: string, at: string) => ({ id, external_ref: ref, created_at: at, status: "running" }) as unknown as Task;

test("a running task's issue opens the task even when its row has no task_id", () => {
  const tasks = { "t-old": task("t-old", "jira:VL-1", "2026-12-01"), "t-new": task("t-new", "jira:VL-1", "2026-12-05") };
  const [row] = withTasks([{ ref: "jira:VL-1", task_id: null, task_status: null }], tasks)!;
  expect(row.task_id).toBe("t-new");
  expect(row.task_status).toBe("running");
});

test("a row with its own task, a split issue and an issue with no task keep what they have", () => {
  const tasks = { "t-1": task("t-1", "jira:VL-2", "2026-12-05") };
  const rows = withTasks(
    [
      { ref: "jira:VL-2", task_id: "t-9" },
      { ref: "jira:VL-2", task_id: null, was_split: true },
      { ref: "jira:VL-3", task_id: null },
    ],
    tasks,
  )!;
  expect(rows.map((r) => r.task_id)).toEqual(["t-9", null, null]);
});
