import { useEffect, useRef } from "react";
import type { Kind } from "../../client";
import { changed } from "../../data";
import { reloadNeeds } from "../overview/needsYou";
import { PLAN_CHANGED } from "./needActions";

// One signal for "this goal changed", so every part of a page that shows the goal reads it again at the same
// moment. Parts that each polled on their own clock disagreed for seconds at a time: an operator who had just
// approved a plan still read "waiting for you to approve" under a goal that was running.
//
// These are the signals of the pages not yet moved to the store (data.ts), which reads again by itself what a
// change touches. A page's own action sends them as soon as the service answers (goalChanged), and the stream of
// changes sends them for what the planner, a run or another operator did (changes.ts, `heard`). Each goes as
// its last listener moves.

export const GOAL_CHANGED = "mh:goal-changed";

// The same for pages that show many goals and tasks at once (the Overview, the menu's lists, a task's page):
// something in the work changed, and each reads again.
export const WORK_CHANGED = "mh:work-changed";

// The kinds of change that are the work: what the old signals stand for.
export const WORK: readonly Kind[] = ["task", "issue", "goal", "plan", "needs"];

// Says the goal changed: every part showing it reads again, with the plan and what needs the operator.
export function goalChanged(goalId: string): void {
  window.dispatchEvent(new CustomEvent(GOAL_CHANGED, { detail: goalId }));
  window.dispatchEvent(new CustomEvent(PLAN_CHANGED));
  window.dispatchEvent(new CustomEvent(WORK_CHANGED));
  void changed({ kinds: WORK, goal: goalId });
  void reloadNeeds();
}

// Says something in the work changed, with no one goal to name: a task's status, a pull request, a budget.
export function workChanged(): void {
  window.dispatchEvent(new CustomEvent(WORK_CHANGED));
  void changed({ kinds: WORK });
  void reloadNeeds();
}

// What the stream of changes heard about the work, as the old signals: that each of these goals changed, and
// that the work did. The store has been told already.
export function heard(goals: string[]): void {
  for (const goal of goals) window.dispatchEvent(new CustomEvent(GOAL_CHANGED, { detail: goal }));
  if (goals.length) window.dispatchEvent(new CustomEvent(PLAN_CHANGED));
  window.dispatchEvent(new CustomEvent(WORK_CHANGED));
}

// Calls reload whenever anything in the work changes.
export function useWorkChanged(reload: () => void): void {
  const latest = useRef(reload);
  latest.current = reload;
  useEffect(() => {
    const heard = () => latest.current();
    window.addEventListener(WORK_CHANGED, heard);
    return () => window.removeEventListener(WORK_CHANGED, heard);
  }, []);
}

// Calls reload whenever the goal changes.
export function useGoalChanged(goalId: string | undefined, reload: () => void): void {
  const latest = useRef(reload);
  latest.current = reload;
  useEffect(() => {
    if (!goalId) return;
    const heard = (event: Event) => {
      if ((event as CustomEvent<string>).detail === goalId) latest.current();
    };
    window.addEventListener(GOAL_CHANGED, heard);
    return () => window.removeEventListener(GOAL_CHANGED, heard);
  }, [goalId]);
}
