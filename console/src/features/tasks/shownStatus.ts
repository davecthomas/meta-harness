import type { Task } from "../../api";
import { heldBy } from "../../components/Outside";

// The status a task shows: a working task whose pull request is open is in its review loop (checks, review,
// fixes), on every page that shows it. One an outside system holds shows that, whatever its own status: a
// failure or an open pull request there asks nothing of anyone until the system is back.
export function shownStatus(task: Pick<Task, "status" | "pr_url"> & Pick<Partial<Task>, "standing" | "said" | "waiting_on">): string {
  if (heldBy(task)) return "waits_outside";
  if (task.status === "running" && task.said?.kind === PAUSED) return "paused_with_goal";
  // A running task that holds for budget or a person's answer is not working: it waits.
  if (task.status === "running" && task.waiting_on) return "waiting";
  return task.status === "running" && task.pr_url ? "in_review" : task.status;
}

// The kind the server records while a task holds because its goal is paused (said.py paused_with_goal).
const PAUSED = "paused_with_goal";
// Statuses of a task that is over, which a pause does not change.
const OVER = new Set(["closed", "canceled", "failed"]);

// How a task of a paused goal shows, from the status it would show otherwise. One holding for the pause, or
// waiting to start, is Paused. One whose coding run is finishing its current step is Pausing. One in its review,
// checks or merge goes on, and shows that. kind: the kind of its last status change.
export function withGoalPaused(status: string, kind: string | null | undefined, goalPaused: boolean): string {
  if (kind === PAUSED && !OVER.has(status)) return "paused_with_goal";
  if (!goalPaused || OVER.has(status)) return status;
  if (status === "queued" || status === "blocked") return "paused_with_goal";
  if (status === "running") return "pausing";
  return status;
}

// The kinds of status change the server records for a running task after its pull request merged (said.py):
// waiting for the default branch's checks, and a fix run for ones that failed there.
const AFTER_MERGE = new Set(["merge_checks_waiting", "merge_checks_fixing"]);

// The status the left pane's task list shows. It shows no review step, which a task's page says: a working task
// turns until its pull request merges, then shows the merge until it ends. A task in the needs list (needsYou.ts)
// shows that instead.
export function listedStatus(task: Pick<Task, "id" | "status" | "status_reason"> & Pick<Partial<Task>, "standing" | "said" | "waiting_on">, needed: ReadonlySet<string>): string {
  if (heldBy(task)) return "waits_outside";
  // A task that is over reads as what happened to it, never as one that needs you.
  if (needed.has(task.id) && !task.standing?.over) return "needs_you";
  // The merge commit's checks, or a fix for one that failed there: the kind the server recorded for the status.
  if (task.status === "running" && AFTER_MERGE.has(task.said?.kind ?? "")) return "merged";
  if (task.status === "running" && task.said?.kind === PAUSED) return "paused_with_goal";
  if (task.status === "running" && task.waiting_on) return "waiting";
  return task.status;
}
