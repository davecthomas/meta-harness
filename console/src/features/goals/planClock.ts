// Created by the meta-harness in run t-5cdde46cf1d5:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import type { GoalPlan } from "./api";

// When the planner was asked for the plan it drafts now, or null while it drafts none: once the draft lands, the
// plan waits for the operator, and no planning time counts. The header timer and the "Planning for" line both
// count from it, each reading the one copy of the plan the store holds, so they cannot show different times.
export function draftingSince(plan: Pick<GoalPlan, "planning_task_id" | "planning_asked_at"> | null | undefined): string | null {
  return plan?.planning_task_id ? (plan.planning_asked_at ?? null) : null;
}

// Milliseconds since planning was asked for, never negative.
export function planningElapsed(asked: string, now: number): number {
  return Math.max(0, now - Date.parse(asked));
}
