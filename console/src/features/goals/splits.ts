import type { IssueProgress } from "../../api";

// Which of a goal's issues were split, and into which. Every view of the goal's issues reads it from here, so
// they agree. An issue can come from more than one original.

const AT_WORK = new Set(["running", "taken_over"]);

// Whether the issue's parts run in its place and it has no work of its own going on. The planner decides the
// first (splits.view). A task of its own that is still at work, or whose pull request is ready, shows as it is;
// one that waits for budget or was never started does no work of its own, and its parts stand in for it. Failed
// checks on a task at work are Muxxy's to fix. Who is needed is the list of needs' to say (GoalBoard's columnOf).
export function replaced(issue: IssueProgress): boolean {
  if (!issue.replaced) return false;
  const status = issue.task_status ?? "";
  if (issue.task_waiting_on || issue.refused_reason) return true;
  return !(AT_WORK.has(status) || status === "ready");
}

// The issues each new issue was split from, by its ref.
export function originals(issues: IssueProgress[]): Map<string, string[]> {
  const from = new Map<string, string[]>();
  for (const issue of issues) {
    for (const part of issue.split_into ?? []) from.set(part, [...(from.get(part) ?? []), issue.ref]);
  }
  return from;
}

// Whether an issue's own work is done, as its card's column judges it.
// An issue with a task is finished only when the task ended as done: after its pull request merges, the task
// still waits for the merge commit's checks and may start a fix. One with no task is finished when it is closed
// or its pull request merged. A task canceled because its issue was closed elsewhere counts as done, as the
// planner counts it. A task that failed or was canceled with its issue open stays with a person, even if a
// person merged its pull request by hand.
export function finished(issue: IssueProgress): boolean {
  if (issue.task_id || issue.task_status) {
    return issue.task_status === "closed" || (issue.task_status === "canceled" && issue.state === "closed");
  }
  return issue.state === "closed" || issue.pr_state === "merged";
}

// Where an open split issue stands: done once every issue it was split into is done, running while one of
// them is at work, and queued otherwise. One that failed or is held shows on its own card, not here.
export function splitColumn(issue: IssueProgress, all: Map<string, IssueProgress>): "done" | "running" | "queued" {
  const parts = issue.split_into ?? [];
  if (parts.length && parts.every((ref) => over(ref, all, new Set([issue.ref])))) return "done";
  return parts.some((ref) => atWork(ref, all, new Set([issue.ref]))) ? "running" : "queued";
}

// The issues that run in an open issue's place; null when it runs itself or is done. A part's own parts stand
// in for it when it was split again.
export function inPlace(issue: IssueProgress): string[] | null {
  return issue.state !== "closed" && issue.pr_state !== "merged" && replaced(issue) && issue.split_into?.length ? issue.split_into : null;
}

// path: the issues above this one. One reached twice by different paths is no cycle.
function over(ref: string, all: Map<string, IssueProgress>, path: Set<string>): boolean {
  const issue = all.get(ref);
  if (!issue || path.has(ref)) return false;
  const parts = inPlace(issue);
  return parts ? parts.every((part) => over(part, all, new Set([...path, ref]))) : finished(issue);
}

function atWork(ref: string, all: Map<string, IssueProgress>, seen: Set<string>): boolean {
  const issue = all.get(ref);
  if (!issue || seen.has(ref)) return false;
  seen.add(ref);
  const parts = inPlace(issue);
  if (parts) return parts.some((part) => atWork(part, all, seen));
  if (finished(issue)) return false;
  return AT_WORK.has(issue.task_status ?? "") || Boolean(issue.pr_url && issue.pr_state !== "closed");
}
