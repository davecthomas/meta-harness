// Created by the meta-harness in run t-0dc1dc0e11de:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { Group, Loader, Text } from "@mantine/core";
import { api, type GoalPlan as Plan } from "../../../api";
import { PlanBody } from "../../plan/PlanPage";
import { ApprovedPlan } from "../GoalPlan";
import { goalChanged } from "../goalSync";
import { Empty, ErrorAlert } from "../../../components/ui";
import type { GoalTabProps } from "./types";
import { useData } from "../../../data";

// The plan: laid out for its decision while the goal is planned, and as approved after that. A need about the
// plan opens here (goal-plan).
export function PlanTab(props: GoalTabProps) {
  return (
    <div id="goal-plan">
      <PlanParts {...props} />
    </div>
  );
}

// Which part shows is the plan's decision's (planner/actions.py): whether the plan is still being decided, and
// whether an approved one may be planned again. It is read again whenever the goal changes.
function PlanParts({ goal, load, loadProgress, reload }: GoalTabProps) {
  const { data: read, error: unread } = useData(api.goalPlan(goal.id));
  const shown: Plan | null | undefined = read ?? (unread ? null : undefined);
  const error = !read && unread ? `Could not read the plan: ${unread}. Reload the page to try again.` : null;
  if (error) return <ErrorAlert error={error} />;
  if (shown === undefined) {
    return <Group gap="xs" role="status"><Loader size="xs" /><Text size="sm">Reading the plan.</Text></Group>;
  }
  if (shown?.decision?.planning) {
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
  if (shown?.approved_at) return <ApprovedPlan goal={goal} onPlanAgain={reload} />;
  return <Empty>This goal has no plan.</Empty>;
}
