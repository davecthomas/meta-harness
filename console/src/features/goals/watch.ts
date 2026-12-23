// Created by the meta-harness in run t-cef73ca97377:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import type { Goal } from "../../api";

// Whether the goal watches its label now: it has a watch, and the watch has not stopped.
export function watching(goal: Pick<Goal, "watch">): boolean {
  return !!goal.watch && !goal.watch.stopped_at;
}

// Whether the goal's budget counts one calendar month at a time, as the planner serves it.
export function perMonth(goal: Pick<Goal, "budget_period">): boolean {
  return goal.budget_period === "month";
}

// Whether the goal's plan is being made, as the planner says (plan_pass.planning). An intake on an active goal
// counts, so no page works it out from the goal's status.
export function planningOf(goal: Pick<Goal, "planning">): boolean {
  return !!goal.planning;
}

// The words after a budget's amount: a watching goal's budget runs per month.
export function budgetUnit(goal: Pick<Goal, "budget_period">): string {
  return perMonth(goal) ? " per month" : "";
}

// One label watch turn, in milliseconds: a watch older than this has been read, whatever it recorded.
const WATCH_TURN_MS = 300_000;

// Whether a look has read the goal's label. A goal from before `read_at` has none: it counts as read when it took
// issues in, or its watch began more than one turn ago.
export function labelRead(goal: Pick<Goal, "watch" | "took_in">): boolean {
  const watch = goal.watch;
  if (!watch) return false;
  if (watch.read_at || goal.took_in?.last) return true;
  return Date.now() - new Date(watch.since).getTime() > WATCH_TURN_MS;
}
