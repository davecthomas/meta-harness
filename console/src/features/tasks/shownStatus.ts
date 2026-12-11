import { useMemo } from "react";
import type { Task, TaskStanding } from "../../api";
import { useNeedsYou } from "../overview/needsYou";

// The statuses of a task that is over, as the server counts them (shown.py OVER): nothing moves it on by itself.
const ENDED = ["closed", "failed", "canceled"];

// Whether a task with this status has ended. The one copy of that list in the console.
export function taskEnded(status: string): boolean {
  return ENDED.includes(status);
}

// Whether a task is still going. Its standing says so once the Task Manager has looked at it, whatever the status
// says. Before that first pass the server serves no standing, and a task whose status has not ended is going.
export function taskLive(standing: TaskStanding | null | undefined, status?: string): boolean {
  return standing ? !standing.over : !!status && !taskEnded(status);
}

// The status a task shows, on every page: the one the Task API serves as `shown` (src/meta_harness/shown.py), which
// already knows its review, its hold, an outside system and its goal's pause. A page adds one thing, from the one
// list of needs: a task that list asks about shows Needs you. No page works a label out from a task's own fields.
// A task read before the server served `shown` shows its stored status.
export function statusOf(task: Pick<Task, "id" | "status"> & Pick<Partial<Task>, "shown" | "standing">, needed?: ReadonlySet<string>): string {
  const shown = task.shown ?? task.status;
  // A task that is over reads as what happened to it, and one an outside system holds asks nothing of anyone.
  if (needed?.has(task.id) && !task.standing?.over && shown !== "waits_outside") return "needs_you";
  return shown;
}

// The ids of the tasks the list of needs asks about (needsYou.ts), for statusOf.
export function useNeededTasks(): ReadonlySet<string> {
  const { items } = useNeedsYou();
  return useMemo(() => new Set((items ?? []).flatMap((i) => (i.need.task_id ? [i.need.task_id] : []))), [items]);
}
