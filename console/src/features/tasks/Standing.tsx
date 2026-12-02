import { say } from "../../said";
import type { TaskStanding } from "../../api";

// A task's standing in one line, for a list: why it is where it is, and for a person what to do. A task's own
// page says it in the Task Manager's panel (TaskManagerPanel.tsx).
export function standingLine(standing: TaskStanding): string {
  const reason = say(standing.reason);
  return standing.ask ? `${reason} ${say(standing.ask)}` : reason;
}
