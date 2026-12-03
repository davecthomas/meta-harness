// Created by the meta-harness in run t-379e12c5280b:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { Text } from "@mantine/core";
import type { ReactNode } from "react";
import type { MhEvent } from "../../api";
import { when } from "../../components/ui";

const ENDED = ["closed", "failed", "canceled"];

// When the task last ended: the time of its newest status change, if that change ended it. A task running
// again after a retry has not ended. updated_at is not used: any later write moves it.
export function endedAt(events: MhEvent[]): string | null {
  let last: MhEvent | null = null;
  for (const e of events) {
    if (e.event_type === "task_status_changed" && (!last || e.position > last.position)) last = e;
  }
  return last && ENDED.includes(last.payload.to) ? last.time_utc : null;
}

// The Created and Completed rows of a task's details.
export function taskTimeFacts(created: string, events: MhEvent[], status: string): [string, ReactNode][] {
  const ended = ENDED.includes(status) ? endedAt(events) : null;
  return [
    ["Created", <Text size="sm" data-testid="task-created">{when(created)}</Text>],
    ["Completed", <Text size="sm" data-testid="task-completed" c={ended ? undefined : "dimmed"}>{ended ? when(ended) : "Not yet"}</Text>],
  ];
}
