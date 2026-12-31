import type { PullCheck } from "../../api";

// A check GitHub has finished with, however it ended. One still queued or running has not.
export const ended = (check: PullCheck) => check.status === "completed";

// How a check that completed ended, as the server says it. One with an ending the server did not name did not
// finish, as the server reads it (failures.of_check).
export const endedAs = (check: PullCheck): "passed" | "failed" | "stopped" =>
  check.ended === "passed" || check.ended === "failed" ? check.ended : "stopped";

// How long a check has run, or ran. Counted here while it is still going, from when it started.
export function ran(check: PullCheck, now: number): number | null {
  if (check.seconds !== null) return check.seconds * 1000;
  return check.started_at && !ended(check) ? Math.max(0, now - Date.parse(check.started_at)) : null;
}

// What the table and the diagram say when a newer commit's run stands in for this one.
export function replacedNote(check: PullCheck): string | null {
  if (!check.replaced) return null;
  const what = check.replaced.ended === "failed" ? "Failed here." : check.replaced.said || "Stopped here.";
  return `${what} The newer commit's run counts instead.`;
}
