// Created by the meta-harness in run t-5cdde46cf1d5:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { useSyncExternalStore } from "react";

// One start time and one clock tick for a goal being planned. The header timer and the "Planning for" line
// both read them from here, so they cannot show different times.

const starts = new Map<string, string>();
const startListeners = new Set<() => void>();

// GoalPlan tells the page when planning was asked for, as the planner served it.
export function setPlanningStart(goalId: string, asked: string | null | undefined): void {
  if (asked ? starts.get(goalId) === asked : !starts.has(goalId)) return;
  if (asked) starts.set(goalId, asked);
  else starts.delete(goalId);
  startListeners.forEach((l) => l());
}

export function usePlanningStart(goalId: string): string | null {
  return useSyncExternalStore(
    (l) => {
      startListeners.add(l);
      return () => void startListeners.delete(l);
    },
    () => starts.get(goalId) ?? null,
  );
}

let tickNow = Date.now();
let timer: ReturnType<typeof setInterval> | null = null;
const tickListeners = new Set<() => void>();

function subscribeTick(l: () => void): () => void {
  if (!timer) {
    tickNow = Date.now();
    timer = setInterval(() => {
      tickNow = Date.now();
      tickListeners.forEach((fn) => fn());
    }, 1000);
  }
  tickListeners.add(l);
  return () => {
    tickListeners.delete(l);
    if (!tickListeners.size && timer) {
      clearInterval(timer);
      timer = null;
    }
  };
}

// The shared clock: the same value for every reader, new each second.
export function useClock(): number {
  return useSyncExternalStore(subscribeTick, () => tickNow);
}

// Milliseconds since planning was asked for, never negative.
export function planningElapsed(asked: string, now: number): number {
  return Math.max(0, now - Date.parse(asked));
}
