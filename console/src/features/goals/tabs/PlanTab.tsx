// Created by the meta-harness in run t-0dc1dc0e11de:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { PlanBody } from "../../plan/PlanPage";
import { ApprovedPlan } from "../GoalPlan";
import { goalChanged } from "../goalSync";
import { Empty } from "../../../components/ui";
import type { GoalTabProps } from "./types";

// The plan: laid out for its decision while the goal is planned, and as approved after that. A need about the
// plan opens here (goal-plan).
export function PlanTab(props: GoalTabProps) {
  return (
    <div id="goal-plan">
      <PlanParts {...props} />
    </div>
  );
}

function PlanParts({ goal, load, loadProgress, reload }: GoalTabProps) {
  if (goal.status === "planning") {
    return (
      <PlanBody
        goal={goal}
        onChanged={() => void load(true)}
        onApproved={() => {
          // Approved: the goal is running now, and every part of the page says so in the same moment.
          void load().then(() => goalChanged(goal.id));
          void loadProgress();
        }}
      />
    );
  }
  if (goal.plan_approved_at) {
    return <ApprovedPlan goal={goal} onPlanAgain={["active", "stalled"].includes(goal.status) ? reload : undefined} />;
  }
  return <Empty>This goal has no plan.</Empty>;
}
