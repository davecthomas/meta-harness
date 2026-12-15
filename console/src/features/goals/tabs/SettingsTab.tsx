// Created by the meta-harness in run t-0dc1dc0e11de:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { type ReactNode } from "react";
import { Text } from "@mantine/core";
import { ActsAs } from "../ActsAs";
import { ProvenanceEdit } from "../provenanceHeaders";
import { StrictIssuesEdit } from "../sizing";
import { AssigneeField, ParallelEdit, ParentField, PriorityEdit } from "../GoalFields";
import { api, type Goal } from "../../../api";
import { Facts, when } from "../../../components/ui";
import type { GoalTabProps } from "./types";
import { useData } from "../../../data";

// The goal's other settings, open. What it is made of, its budget and its start are in About this goal (GoalSummary).
export function SettingsTab({ goal, open, saveField }: GoalTabProps) {
  const systemParallel = useData(api.limits()).data?.max_parallel ?? null;
  const editable = { goal, readOnly: !open, save: saveField };
  return (
    <div id="goal-settings-body" data-testid="goal-settings">
      <Facts
        items={[
          ["Assignee", <AssigneeField goal={goal} />],
          // Only Jira has a parent setting.
          ...(goal.tracker === "jira" ? [["Parent", <ParentField goal={goal} />] as [string, ReactNode]] : []),
          ["GitHub access", <ActsAs goal={goal} readOnly={!open} />],
          ["Priority", <PriorityEdit {...editable} />],
          ["Parallel tasks", <ParallelEdit {...editable} system={systemParallel} />],
          ["Don't start incomplete issues", <StrictIssuesEdit goal={goal} readOnly={!open} save={(fields) => saveField(fields as Partial<Goal>)} />],
          ["Mark new files with their run", <ProvenanceEdit goal={goal} readOnly={!open} save={(fields) => saveField(fields as Partial<Goal>)} />],
          ["Created", <Text size="sm">{goal.created_by}, {when(goal.created_at)}</Text>],
          ...(goal.closed_at ? [[goal.status === "met" ? "Met" : "Ended", <Text size="sm">{when(goal.closed_at)}</Text>] as [string, ReactNode]] : []),
        ]}
      />
    </div>
  );
}
