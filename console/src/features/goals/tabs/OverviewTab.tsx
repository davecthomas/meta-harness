// Created by the meta-harness in run t-0dc1dc0e11de:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { AlreadyDone } from "../AlreadyDone";
import { GoalSummary } from "../GoalSummary";
import { PlannerUpdates } from "../PlannerUpdates";
import { SpecView } from "../SpecView";
import { DocumentReview } from "../DocumentReview";
import { WhatsLeft } from "../WhatsLeft";
import { Narrative } from "../../narratives/Narrative";
import { trackerTitle, type Goal } from "../../../api";
import type { GoalTabProps } from "./types";
import { autonomyOf } from "../autonomy";
import { planningOf } from "../watch";

// Whether a plan exists: the goal is past its Plan stage, or in it with the planner done writing.
function hasPlan(goal: Goal): boolean {
  if (!goal.stage || !goal.stages) return false;
  const at = goal.stages.indexOf(goal.stage) - goal.stages.indexOf("plan");
  return at > 0 || (at === 0 && !goal.planning);
}

// The goal's introduction: its document's review, where it was planned from, the planner's word, the story of its work
// and what comes next.
export function OverviewTab({ goal, open, changes, followUp, progress }: GoalTabProps) {
  const planning = planningOf(goal);
  return (
    <>
      {/* A goal whose document is reviewed before it is planned: what each review found, what Muxxy did about it,
          and what it asks, first, since it is what the goal is doing. */}
      {goal.stages?.includes("review") && <DocumentReview goal={goal} />}
      <GoalSummary goal={goal} changes={changes} />
      {goal.spec && <SpecView goalId={goal.id} spec={goal.spec} planned={hasPlan(goal)} />}
      {/* A goal still being planned has no work to tell of: the line at the top of the page says what Muxxy does with
          its plan, and the plan is in the Plan tab. */}
      {!planning && <Narrative title="Narrative so far" goalId={goal.id} />}
      {!planning && <PlannerUpdates goalId={goal.id} open={open} changes={changes} label={goal.label ?? null} standing={goal.standing} />}
      {/* What the goal leaves: its follow-ups, the issues an ended goal left with the button that closes them, and
          the planner's suggestions, by themselves once the goal has ended and when asked while it runs. Keyed by the
          goal, so the page of a goal started from it opens on Plan it first, with nothing checked. */}
      <WhatsLeft key={goal.id} goalId={goal.id} ended={!open} followUp={followUp} planning={planning} autonomy={autonomyOf(goal)} tracker={trackerTitle(goal.tracker ?? "github")} />
      <AlreadyDone goalId={goal.id} issues={progress ?? []} />
    </>
  );
}
