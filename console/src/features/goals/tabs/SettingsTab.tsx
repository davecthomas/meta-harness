// Created by the meta-harness in run t-0dc1dc0e11de:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { type ReactNode } from "react";
import { Group, Text } from "@mantine/core";
import { ActsAs } from "../ActsAs";
import { ProvenanceEdit } from "../provenanceHeaders";
import { STRICT_LABEL, StrictIssuesEdit } from "../sizing";
import { AssigneeField, ParentField } from "../GoalFields";
import { ChangePencil } from "../ChangePencil";
import { parallelLabel } from "../parallel";
import { api, type Goal } from "../../../api";
import { Facts } from "../../../components/ui";
import type { GoalTabProps } from "./types";
import { useData } from "../../../data";
import { dateTimeWithZone } from "../../../display";

// A value shown as text, with the pencil that opens Change goal at step 4, while the viewer may change the goal.
function Pencilled({ goalId, what, field, changes, children }: { goalId: string; what: string; field: string; changes: boolean; children: ReactNode }) {
  return (
    <Group gap="xs" wrap="nowrap" align="flex-start">
      {children}
      {changes && <ChangePencil goalId={goalId} step={4} what={what} field={field} />}
    </Group>
  );
}

// The goal's other settings, open. What it is made of, its budget and its start are in About this goal (GoalSummary).
export function SettingsTab({ goal, changes, saveField }: GoalTabProps) {
  const systemParallel = useData(api.limits()).data?.max_parallel ?? null;
  return (
    <div id="goal-settings-body" data-testid="goal-settings">
      <Facts
        items={[
          ["Assignee", <AssigneeField goal={goal} />],
          // Only Jira has a parent setting.
          ...(goal.tracker === "jira" ? [["Parent", <ParentField goal={goal} />] as [string, ReactNode]] : []),
          ["GitHub access", <ActsAs goal={goal} readOnly={!changes} />],
          ["Priority", (
            <Pencilled goalId={goal.id} what="priority" field="priority" changes={changes}>
              <Text size="sm">
                {goal.priority} <Text span size="sm" c="dimmed">A goal with a higher number runs first.</Text>
              </Text>
            </Pencilled>
          )],
          ["Parallel tasks", (
            <Pencilled goalId={goal.id} what="parallel tasks" field="parallel" changes={changes}>
              <Text size="sm">{parallelLabel(goal.max_parallel, systemParallel)}</Text>
            </Pencilled>
          )],
          [STRICT_LABEL, <StrictIssuesEdit goal={goal} readOnly={!changes} save={(fields) => saveField(fields as Partial<Goal>)} />],
          ["Mark new files with their run", <ProvenanceEdit goal={goal} readOnly={!changes} save={(fields) => saveField(fields as Partial<Goal>)} />],
          ["Created", <Text size="sm">{goal.created_by}, {dateTimeWithZone(goal.created_at)}</Text>],
          ...(goal.closed_at ? [[goal.status === "met" ? "Met" : "Ended", <Text size="sm">{dateTimeWithZone(goal.closed_at)}</Text>] as [string, ReactNode]] : []),
        ]}
      />
    </div>
  );
}
