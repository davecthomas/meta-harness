// Created by the meta-harness in run t-e2c8ee94d61a:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import type { Task } from "../../api";

// The one wording of a blocked task's wait. It counts the issues still open (waits_on) when the row has
// that field, and every issue it lists (depends_on) for a row from before the field.
export function blockedWait(task: Pick<Task, "depends_on" | "waits_on">): string {
  const n = (task.waits_on ?? task.depends_on)?.length ?? 0;
  return `Waiting for ${n === 1 ? "another issue" : n ? `${n} other issues` : "other issues"} to close`;
}
