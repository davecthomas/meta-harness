import type { TaskHold } from "../../api";
import type { Served } from "../../said";
import served from "../../../../tests/waits_cases.json";

// For tests: a hold and a wait as the Task API serves them. The sentences are the server's own
// (tests/waits_cases.json, which tests/test_said.py holds to said.py), so a test here reads what a person does.

type Waits = Served & { short?: string };
const CASES = served as unknown as Record<string, Waits>;
const LIFTED_BY: Record<string, TaskHold["move"]> = { goal_budget: "raise_goal_budget", goal_status: "open_goal", kill_switch: null };

// What the server serves for a queued task nothing holds.
export const STARTS: Waits = CASES.next;

export function hold(kind: TaskHold["kind"], reason: string, detail: Record<string, unknown> = {}): TaskHold {
  const restarting = kind === "goal_status" && ["active"].includes(String(detail.status));
  const none = kind === "system_lane" && detail.slots === 0;
  const yours = none || (kind in LIFTED_BY && !restarting);
  const name = restarting ? "goal_restarting" : none ? "system_lane_none" : kind;
  const said = CASES[name] ? { ...CASES[name], raw: reason } : null;
  return {
    kind, reason, detail, since: "2026-11-11T09:00:00Z", last_checked: "2026-11-11T13:00:00Z",
    yours, move: none ? "open_task_policy" : yours ? LIFTED_BY[kind] : null, restarting, said,
  };
}
