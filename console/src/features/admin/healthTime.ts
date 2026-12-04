import type { HealthProblem } from "./api";

// Small helpers the Health page's cards share: whether a problem is dismissed, the order cards stand in, and a
// time short enough for one line.

export const isDismissed = (p: HealthProblem): boolean => p.dismissed !== null || p.state === "dismissed";

// The planner's order, with dismissed problems after the rest.
export function dismissedLast(problems: HealthProblem[]): HealthProblem[] {
  return [...problems.filter((p) => !isDismissed(p)), ...problems.filter(isDismissed)];
}

// The time of day when it is today, the month and day otherwise.
export function shortWhen(iso: string, now: Date = new Date()): string {
  const at = new Date(iso);
  if (at.toDateString() === now.toDateString()) return at.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
  return at.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}
