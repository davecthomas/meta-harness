// Created by the meta-harness in run t-2f70663749b6:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import type { ReactNode } from "react";
import { Badge } from "@mantine/core";
import type { Goal } from "../../api";
import { Said } from "../../components/Said";
import { labelRead, planningOf, watching } from "./watch";

// Whether the goal can take issues by their label now. A goal from a document has no sweep before its plan, so its
// label text would say something untrue until it reaches that stage.
export function useTakesByLabel(goal: Goal): boolean {
  const stages = goal.stages ?? [];
  const at = goal.stage ? stages.indexOf(goal.stage) : -1;
  return !(at >= 0 && at < stages.indexOf("plan"));
}

// What to tell the operator about a goal that has no tasks, so its Work tab and its row in the left pane say the
// same thing. status: the goal's status as the operator sees it (goalStatus), which tells not started from the rest.
export function noTasksSaid(goal: Goal, status: string, byLabel = true): ReactNode {
  if (status === "not_started") return "No tasks yet. They appear when the goal starts.";
  // A pull request goal's one task is made at its first sweep: it takes no issue.
  if (goal.pull_request) return goal.ended ? "The goal ended before its task was made." : "Muxxy is making the task that reviews the pull request.";
  if (watching(goal) && goal.status === "active" && !planningOf(goal)) {
    const label = goal.label ?? "its label";
    return labelRead(goal) ? `Watching ${label}. No open issues.` : `Watching ${label}. Reading its issues.`;
  }
  // What comes once the plan is approved, as the planner says it (said.awaited).
  if (planningOf(goal)) return goal.awaited ? <Said served={goal.awaited.tasks} /> : "Muxxy is planning this goal.";
  if (goal.ended) return "The goal ended before it had any tasks.";
  if (goal.tracker === "mh") return goal.awaited ? <Said served={goal.awaited.tasks} /> : "No tasks yet.";
  if (!byLabel) return "No tasks yet.";
  return (
    <>
      No issues yet. {goal.label ? <>Label an open issue <Badge variant="outline" tt="none" radius="sm">{goal.label}</Badge> in one of the goal's repos, or pick issues with Add issues.</> : "Pick issues with Add issues."} {goal.awaited && <Said served={goal.awaited.issues} />}
    </>
  );
}
