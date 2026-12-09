// Created by the meta-harness in run t-0dc1dc0e11de:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { type ReactNode, useEffect, useState } from "react";
import { Stack, Text } from "@mantine/core";
import { ActsAs } from "../ActsAs";
import { BudgetRow } from "../budget";
import { issueSourceLabel } from "../issueSource";
import { ProvenanceEdit } from "../provenanceHeaders";
import { StrictIssuesEdit } from "../sizing";
import { AssigneeField, AutonomyEdit, LabelEdit, ParallelEdit, ParentField, PriorityEdit, ReposEdit } from "../GoalFields";
import { api, trackerTitle, type Goal } from "../../../api";
import { Facts, when } from "../../../components/ui";
import type { GoalTabProps } from "./types";
import { notMoved } from "../../../client";

// The goal's settings, open: what it takes in, who works it, its budget and when it ran.
export function SettingsTab({ goal, open, saveField }: GoalTabProps) {
  const [systemParallel, setSystemParallel] = useState<number | null>(null);
  useEffect(() => {
    notMoved(api.limits()).then((l) => setSystemParallel(l.max_parallel), () => setSystemParallel(null));
  }, []);
  const editable = { goal, readOnly: !open, save: saveField };
  return (
    <div id="goal-settings-body" data-testid="goal-settings">
      <Facts
        items={[
          [
            "Where its issues come from",
            <Stack gap={0}>
              <Text size="sm">{issueSourceLabel(goal.modality)}</Text>
              <Text size="sm" c="dimmed">Set when the goal was created. It can't be changed.</Text>
            </Stack>,
          ],
          // One tracker for all the goal's issues, fixed when it was created.
          [
            "Issue tracker",
            <Text size="sm">
              {trackerTitle(goal.tracker ?? "github")}
              {Object.entries(goal.tracker_settings ?? {}).filter(([name]) => name !== "assignee" && name !== "parent").map(([name, value]) => (name === "assigned" && value === "yes" ? ", takes the issues assigned to Muxxy" : `, ${name} ${value}`)).join("")}
              <Text span size="sm" c="dimmed" display="block">Set when the goal was created. It can't be changed.</Text>
            </Text>,
          ],
          ["Assignee", <AssigneeField goal={goal} />],
          // Only Jira has a parent setting.
          ...(goal.tracker === "jira" ? [["Parent", <ParentField goal={goal} />] as [string, ReactNode]] : []),
          ["Label", <LabelEdit {...editable} />],
          ["Repos", <div id="goal-repos"><ReposEdit {...editable} /></div>],
          ["GitHub access", <ActsAs goal={goal} readOnly={!open} />],
          ["How much Muxxy does without asking", <AutonomyEdit {...editable} />],
          // The amount, what happens when it is reached, and the allowed overage, in one row.
          ["Budget", <BudgetRow {...editable} />],
          ["Priority", <PriorityEdit {...editable} />],
          ["Parallel tasks", <ParallelEdit {...editable} system={systemParallel} />],
          ["Don't start incomplete issues", <StrictIssuesEdit goal={goal} readOnly={!open} save={(fields) => saveField(fields as Partial<Goal>)} />],
          ["Mark new files with their run", <ProvenanceEdit goal={goal} readOnly={!open} save={(fields) => saveField(fields as Partial<Goal>)} />],
          ["Created", <Text size="sm">{goal.created_by}, {when(goal.created_at)}</Text>],
          ["Started", <Text size="sm">{goal.started_at ? when(goal.started_at) : "Not started"}</Text>],
          ...(goal.closed_at ? [[goal.status === "met" ? "Met" : "Ended", <Text size="sm">{when(goal.closed_at)}</Text>] as [string, ReactNode]] : []),
        ]}
      />
    </div>
  );
}
