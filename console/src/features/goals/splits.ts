import type { IssueProgress } from "../../api";

// Which of a goal's issues were split, and into which. Every view of the goal's issues reads it from here, so
// they agree. An issue can come from more than one original. Whether a split issue's parts run in its place, so it
// is drawn and counted as none of the goal's work, is its served `card` (hasCard, GoalBoard.tsx).

// The issues each new issue was split from, by its ref.
export function originals(issues: IssueProgress[]): Map<string, string[]> {
  const from = new Map<string, string[]>();
  for (const issue of issues) {
    for (const part of issue.split_into ?? []) from.set(part, [...(from.get(part) ?? []), issue.ref]);
  }
  return from;
}
