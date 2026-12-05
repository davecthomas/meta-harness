import { useMemo } from "react";
import type { Task } from "../../api";
import { useNeedsYou } from "../overview/needsYou";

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
