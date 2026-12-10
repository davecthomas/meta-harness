// Created by the meta-harness in run t-0dc1dc0e11de:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { AlreadyDone } from "../AlreadyDone";
import { LeftOpenIssues } from "../LeftOpenIssues";
import { NextSteps } from "../NextSteps";
import { PlannerUpdates } from "../PlannerUpdates";
import { SpecView } from "../SpecView";
import { Narrative } from "../../narratives/Narrative";
import { trackerTitle } from "../../../api";
import type { GoalTabProps } from "./types";
import { autonomyOf } from "../autonomy";
import { planningOf } from "../watch";

// The goal's introduction: where it was planned from, the planner's word, the story of its work and what comes next.
export function OverviewTab({ goal, tasks, open, progress, reload }: GoalTabProps) {
  const planning = planningOf(goal);
  const watch = `${goal.status}:${Object.values(tasks).map((t) => t.status).join(",")}`;
  return (
    <>
      {goal.spec && <SpecView goalId={goal.id} spec={goal.spec} />}
      {/* A goal still being planned has no work to tell of, and its plan is in the Plan tab. */}
      {!planning && <Narrative title="Narrative so far" path={`/v1/goals/${goal.id}/narrative`} watch={watch} />}
      {!planning && <PlannerUpdates goalId={goal.id} open={open} label={goal.label ?? null} />}
      {/* What the planner would do next: by itself once the goal has ended, and when asked while it runs. */}
      <NextSteps goalId={goal.id} ended={!open} planning={planning} watch={watch} autonomy={autonomyOf(goal)} />
      {/* An ended goal says what it left open in its tracker, with the button that closes it. */}
      {!open && <LeftOpenIssues goalId={goal.id} tracker={trackerTitle(goal.tracker ?? "github")} onClosed={reload} />}
      <AlreadyDone goalId={goal.id} issues={progress ?? []} watch={goal.status} />
    </>
  );
}
