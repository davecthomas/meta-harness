import type { Task } from "../../api";
import { heldBy } from "../../components/Outside";

// The status a task shows: a working task whose pull request is open is in its review loop (checks, review,
// fixes), on every page that shows it. One an outside system holds shows that, whatever its own status: a
// failure or an open pull request there asks nothing of anyone until the system is back.
export function shownStatus(task: Pick<Task, "status" | "pr_url"> & Pick<Partial<Task>, "standing">): string {
  if (heldBy(task)) return "waits_outside";
  return task.status === "running" && task.pr_url ? "in_review" : task.status;
}

// The status the left pane's task list shows. It shows no review step, which a task's page says: a working task
// turns until its pull request merges, then shows the merge until it ends. A task in the needs list (needsYou.ts)
// shows that instead.
export function listedStatus(task: Pick<Task, "id" | "status" | "status_reason"> & Pick<Partial<Task>, "standing">, needed: ReadonlySet<string>): string {
  if (heldBy(task)) return "waits_outside";
  // A task that is over reads as what happened to it, never as one that needs you.
  if (needed.has(task.id) && !task.standing?.over) return "needs_you";
  // The merge commit's checks, or a fix for one that failed there: the step the supervisor serves is Merge.
  if (task.status === "running" && task.standing?.step?.name === "Merge") return "merged";
  return task.status;
}
