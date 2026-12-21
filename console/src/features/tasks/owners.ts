// Created by the meta-harness in run t-639a8519c6a2:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import type { Task } from "../../api";

// Who owns a step, as a reader names them. The owner is the one the supervisor serves in the task's standing:
// the badge, the step list and the Task Manager's panel all read it from there and name the same one.
const OWNERS: Record<string, string> = {
  operator: "You",
  sysadmin: "A sysadmin",
  supervisor: "The Task Manager",
  scheduler: "The scheduler",
  planner: "The Goal Planner",
  workflow: "The workflow",
  outside: "An outside service",
};

// The owner of the task's current step, or "" for a task that is over: nobody owns a past event.
export function stepOwner(task: Pick<Partial<Task>, "standing">): string {
  const standing = task.standing;
  if (!standing || standing.over) return "";
  return standing.step?.owner ?? standing.owner ?? "";
}

export const ownerName = (owner: string): string => OWNERS[owner] ?? "";
