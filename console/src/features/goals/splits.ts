import type { IssueProgress } from "../../api";

// Which of a goal's issues were split, and into which. Every view of the goal's issues reads it from here, so
// they agree. An issue can come from more than one original.

// Whether the issue's parts run in its place and it has no work of its own going on: the planner decides
// (planner/board.py split_in_place), and where a split issue stands on the Board comes with it (column).
export function replaced(issue: Pick<IssueProgress, "split_in_place">): boolean {
  return Boolean(issue.split_in_place);
}

// The issues each new issue was split from, by its ref.
export function originals(issues: IssueProgress[]): Map<string, string[]> {
  const from = new Map<string, string[]>();
  for (const issue of issues) {
    for (const part of issue.split_into ?? []) from.set(part, [...(from.get(part) ?? []), issue.ref]);
  }
  return from;
}
