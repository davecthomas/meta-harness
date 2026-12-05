import type { TaskHold } from "../../api";
import { moneyText } from "../../money";

// Why the scheduler holds a task, in words a person uses: what it waits for. Whose it is to lift, and the move
// that lifts it, are the scheduler's to serve (held.yours, held.move); this is a table of words by kind. The
// scheduler's own reason names paths and IDs; it stays in the event for whoever debugs the scheduler.

export type HoldWords = { line: string; short: string };

export function holdWords(held: Pick<TaskHold, "kind" | "reason" | "detail" | "restarting">): HoldWords {
  const detail = held.detail ?? {};
  const goal = String(detail.status ?? "not active");
  switch (held.kind) {
    case "repo_area":
      return { line: "Another task is changing the same files. This one starts when that task finishes.", short: "waiting for a task that changes the same files" };
    case "goal_parallel":
      return { line: "Its goal already has as many tasks running as it allows. This one starts when one finishes.", short: "waiting for a running task to finish" };
    case "system_parallel":
      return { line: "Muxxy is running as many users' tasks as it allows. This one starts when one finishes.", short: "waiting for a running task to finish" };
    case "system_lane":
      // A sysadmin goal's task runs only in the slots kept for system health (detail.slots, the task policy's
      // system_parallel), never in a user's.
      return detail.slots === 0
        ? { line: "No task slots are kept for system health. Set System health tasks in the task policy to start it.", short: "no system health slots" }
        : { line: "The task slots kept for system health are all in use. This one starts when one finishes.", short: "waiting for a system health slot" };
    case "goal_unread":
      return { line: "Muxxy could not read its goal, so it waits. Muxxy tries again on its own.", short: "waiting to read its goal" };
    case "goal_budget":
      return { line: "Its goal is out of budget. Raise the budget to carry on.", short: "goal is out of budget" };
    case "goal_status":
      return held.restarting
        ? { line: "Its goal is starting again. This one starts once it has.", short: "goal is restarting" }
        : { line: `Its goal is ${goal}. Resume the goal to start it.`, short: `goal is ${goal}` };
    case "kill_switch":
      return { line: "All work is stopped. The banner at the top says why.", short: "all work is stopped" };
    case "draining":
      return { line: "A deploy is in progress. This one starts when it ends.", short: "waiting for a deploy to finish" };
    case "start_failed":
      return { line: "It failed to start. Muxxy tries again on its own.", short: "failed to start, trying again" };
    default:
      // A kind this table lacks: the page draws the scheduler's reason through Said (HoldLine).
      return { line: "", short: "waiting" };
  }
}

// A task_held event's line: the plain sentence for a kind the console knows, else the scheduler's reason.
export function heldLine(payload: Record<string, unknown>): string {
  const reason = String(payload.reason ?? "");
  const kind = payload.kind as TaskHold["kind"] | undefined;
  if (!kind || kind === "goal_status" || kind === "goal_budget") return moneyText(reason);
  return holdWords({ kind, reason, detail: {} }).line;
}
