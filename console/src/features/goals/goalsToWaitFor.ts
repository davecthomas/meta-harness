// Created by the meta-harness in run t-df9bb3bc3db7:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import type { Goal } from "../../api";

// The statuses of a goal that has not ended: the ones a new goal may wait for (planner/store.py OPEN_GOAL_STATUSES).
export const OPEN_STATUSES = ["planning", "active", "paused", "stalled", "budget_exhausted", "reviewing"];

// The most goals one page of GET /v1/goals serves.
export const PAGE = 1000;

// A list of names as "a", "a and b" or "a, b and c".
export function joined(names: string[]): string {
  return names.length > 1 ? `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}` : (names[0] ?? "");
}

// The sentence for a goal that waits, from the names of the goals it waits for.
export function startsWhen(names: string[]): string {
  return `Starts when ${joined(names)} end.`;
}

// The goals to offer, those that share a repo with the new goal first. Each keeps the order it was served in.
export function offeredFirst(goals: Goal[], repos: string[]): { near: Goal[]; other: Goal[] } {
  const near = goals.filter((g) => g.repos.some((r) => repos.includes(r)));
  return { near, other: goals.filter((g) => !near.includes(g)) };
}
