import type { HealthProblem } from "./api";

// Small helpers the Health page's cards share: whether a problem is dismissed, and a time short enough for one line.

// The planner sends a dismissal only with a dismissed problem.
export const isDismissed = (p: HealthProblem): boolean => p.dismissed !== null;

// The time of day when it is today, the month and day otherwise.
export function shortWhen(iso: string, now: Date = new Date()): string {
  const at = new Date(iso);
  if (at.toDateString() === now.toDateString()) return at.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
  return at.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}
