// Created by the meta-harness in run t-0dc1dc0e11de:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { Group, Loader, Text } from "@mantine/core";
import { api, type GoalPlan as Plan } from "../../../api";
import { PlanBody } from "../../plan/PlanPage";
import { ApprovedPlan } from "../GoalPlan";
import { PlanSteps } from "../PlanSteps";
import { Empty, ErrorAlert } from "../../../components/ui";
import { openText } from "../../../components/ReadFailed";
import type { GoalTabProps } from "./types";
import { useData } from "../../../data";

// The plan: laid out for its decision while the goal is planned, and as approved after that. A plan nobody
// approved, of a goal canceled or paused while it planned, shows under the decision's sentence that says so. A
// need about the plan opens here (goal-plan).
export function PlanTab(props: GoalTabProps) {
  return (
    <div id="goal-plan">
      <PlanParts {...props} />
    </div>
  );
}

// Which part shows is the plan's decision's (planner/actions.py): whether the plan is still being decided or was
// never approved, and whether an approved one may be planned again. It is read again whenever the goal changes.
function PlanParts({ goal, load, loadProgress, reload }: GoalTabProps) {
  const { data: read, error: unread } = useData(api.goalPlan(goal.id));
  const shown: Plan | null | undefined = read ?? (unread ? null : undefined);
  const error = !read && unread ? `Could not read the plan: ${openText(unread)}.` : null;
  if (error) return <ErrorAlert error={error} />;
  if (shown === undefined) {
    return <Group gap="xs" role="status"><Loader size="xs" /><Text size="sm">Reading the plan.</Text></Group>;
  }
  if (shown?.decision?.planning || shown?.decision?.state === "not_approved") {
    return (
      <PlanBody
        goal={goal}
        onChanged={() => void load(true)}
        onApproved={() => {
          // Approved: the goal is running now. The store read the plan and the goal again with the approval.
          void load();
          void loadProgress();
        }}
      />
    );
  }
  if (shown?.approved_at) return <ApprovedPlan goal={goal} onPlanAgain={reload} />;
  const steps = shown?.decision?.steps;
  if (steps?.length) {
    return (
      <>
        {shown?.decision?.says && <Text size="sm" mb="sm">{shown.decision.says}</Text>}
        <PlanSteps steps={steps} />
      </>
    );
  }
  return <Empty>This goal has no plan.</Empty>;
}
