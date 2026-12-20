// Created by the meta-harness in run t-379e12c5280b:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { TIPS } from "../help/tips";
import { Text } from "@mantine/core";
import type { ReactNode } from "react";
import type { MhEvent, Task } from "../../api";
import { dateTimeWithZone } from "../../display";

// When the task reached its status: the time of its newest status change, if that change was to this status. A
// change the page has not read yet leaves it unknown rather than naming an older one. updated_at is not used: any
// later write moves it.
export function endedAt(events: MhEvent[], status: string): string | null {
  let last: MhEvent | null = null;
  for (const e of events) {
    if (e.event_type === "task_status_changed" && (!last || e.position > last.position)) last = e;
  }
  return last && last.payload.to === status ? last.time_utc : null;
}

// The Created and Completed rows of a task's details, from the task as the Task API serves it: whether it has ended
// is the server's to say (ended), and it completed when it reached the status it ended in. A task running again
// after a retry has not ended.
export function taskTimeFacts(task: Pick<Task, "created_at" | "status" | "ended">, events: MhEvent[]): ([string, ReactNode] | [string, ReactNode, string])[] {
  const at = task.ended ? endedAt(events, task.status) : null;
  return [
    ["Created", <Text size="sm" data-testid="task-created">{dateTimeWithZone(task.created_at)}</Text>],
    ["Completed", <Text size="sm" data-testid="task-completed" c={at ? undefined : "dimmed"}>{at ? dateTimeWithZone(at) : "Not yet"}</Text>, TIPS.completed],
  ];
}
