import type { Task } from "../../api";

type Row = { ref: string; task_id?: string | null; task_status?: string | null; was_split?: boolean | null };

/** Each issue with the task that works it. A row read before its link recorded the task, or whose link lost it,
 * has no task_id even while its task runs: it takes the goal's newest task for that issue, so a click on its card,
 * node or row opens the task and never the tracker. */
export function withTasks<T extends Row>(issues: T[] | null, tasks: Record<string, Task>): T[] | null {
  if (!issues) return issues;
  const newest = new Map<string, Task>();
  for (const task of Object.values(tasks)) {
    const was = newest.get(task.external_ref);
    if (task.external_ref && (!was || task.created_at > was.created_at)) newest.set(task.external_ref, task);
  }
  return issues.map((issue) => {
    if (issue.task_id || issue.was_split) return issue;
    const task = newest.get(issue.ref);
    if (!task) return issue;
    return "task_status" in issue ? { ...issue, task_id: task.id, task_status: issue.task_status ?? task.status } : { ...issue, task_id: task.id };
  });
}
