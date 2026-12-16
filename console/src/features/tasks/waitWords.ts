// Created by the meta-harness in run t-e2c8ee94d61a:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { refLabel, type Task } from "../../api";

// The issues a blocked task still waits on: the open ones (waits_on) when the row has that field, and every
// issue it lists (depends_on) for a row from before the field.
export const waitedOn = (task: Pick<Task, "depends_on" | "waits_on">): string[] => task.waits_on ?? task.depends_on ?? [];

// The one wording of a blocked task's wait, as plain text for a hover or a place that cannot link: it names the
// issues. WaitLine draws the same words with each name linked.
export function blockedWait(task: Pick<Task, "depends_on" | "waits_on">): string {
  const names = waitedOn(task).map(refLabel);
  if (!names.length) return "Waiting for other issues to close";
  const last = names.pop()!;
  return `Waiting for ${names.length ? `${names.join(", ")} and ` : ""}${last} to finish`;
}
