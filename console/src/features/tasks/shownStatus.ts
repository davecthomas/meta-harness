import type { Task } from "../../api";
import { heldBy } from "../../components/Outside";

// The status a task shows: a working task whose pull request is open is in its review loop (checks, review,
// fixes), on every page that shows it. One an outside system holds shows that, whatever its own status: a
// failure or an open pull request there asks nothing of anyone until the system is back.
export function shownStatus(task: Pick<Task, "status" | "pr_url"> & Pick<Partial<Task>, "standing">): string {
  if (heldBy(task)) return "waits_outside";
  return task.status === "running" && task.pr_url ? "in_review" : task.status;
}

// The merge commit's checks, or a fix for one that failed there: the task's own words for what follows a merge
// (run_service/workflows.py, _after_merge).
const AFTER_MERGE = /on the merge commit/;

// The status the left pane's task list shows. It shows no review step, which a task's page says: a working task
// turns until its pull request merges, then shows the merge until it ends. A task in the needs list (needsYou.ts)
// shows that instead.
export function listedStatus(task: Pick<Task, "id" | "status" | "status_reason"> & Pick<Partial<Task>, "standing">, needed: ReadonlySet<string>): string {
  if (heldBy(task)) return "waits_outside";
  if (needed.has(task.id)) return "needs_you";
  if (task.status === "running" && AFTER_MERGE.test(task.status_reason ?? "")) return "merged";
  return task.status;
}
