import type { IssueProgress } from "../../api";

// Which of a goal's issues were split, and into which. Every view of the goal's issues reads it from here, so
// they agree. An issue can come from more than one original.

// How the planner starts a split issue's held_reason (planner/splits.py and planner/planning.py).
const BY_PLAN = "the plan split it";
const REASON = ["split into", BY_PLAN];
// What comes before the reason a plan gave for its split.
const GIVEN = "which run in its place: ";
const NOT_STARTED = new Set(["queued", "blocked", "canceled"]);

// Whether the issue was split, as the planner's needs judge it (_split_already in planner/actions.py). A split
// under way has made no issues yet, and is not one.
export function wasSplit(issue: IssueProgress): boolean {
  return Boolean(issue.split_into?.length) || REASON.some((start) => issue.held_reason?.startsWith(start));
}

// Whether the issues it was split into run in its place: it was split, and no task of its own is at work or
// needs someone.
export function replaced(issue: IssueProgress): boolean {
  return wasSplit(issue) && (!issue.task_id || issue.task_status === "closed" || issue.task_status === "canceled");
}

// The issues each new issue was split from, by its ref.
export function originals(issues: IssueProgress[]): Map<string, string[]> {
  const from = new Map<string, string[]>();
  for (const issue of issues) {
    for (const part of issue.split_into ?? []) from.set(part, [...(from.get(part) ?? []), issue.ref]);
  }
  return from;
}

// Where an open split issue stands: done once every issue it was split into is closed, as the planner counts
// it (splits.replaced_done), running once work has started on one of them, and queued until then.
export function splitColumn(issue: IssueProgress, all: Map<string, IssueProgress>): "done" | "running" | "queued" {
  const parts = issue.split_into ?? [];
  if (parts.length && parts.every((ref) => all.get(ref)?.state === "closed")) return "done";
  return parts.some((ref) => started(ref, all, new Set([issue.ref]))) ? "running" : "queued";
}

function started(ref: string, all: Map<string, IssueProgress>, seen: Set<string>): boolean {
  const issue = all.get(ref);
  if (!issue || seen.has(ref)) return false;
  seen.add(ref);
  if (issue.state === "closed" || (issue.task_status && !NOT_STARTED.has(issue.task_status))) return true;
  return (issue.split_into ?? []).some((part) => started(part, all, seen));
}

// Whether the issue was split for its size. A plan splits one for its own reason, which whySplit gives.
export function tooLarge(issue: IssueProgress): boolean {
  return issue.size === "large" && !issue.held_reason?.startsWith(BY_PLAN);
}

// Why it was split, as recorded: the plan's reason, or what made it large. Null when none was recorded.
export function whySplit(issue: IssueProgress): string | null {
  const at = issue.held_reason?.indexOf(GIVEN) ?? -1;
  if (at >= 0) return issue.held_reason!.slice(at + GIVEN.length).trim() || null;
  return tooLarge(issue) ? (issue.size_reasons ?? []).join(" ").trim() || null : null;
}
