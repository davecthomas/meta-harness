// Created by the meta-harness in run t-0dc1dc0e11de:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { type ReactNode } from "react";
import { ActionIcon, Group, Text } from "@mantine/core";
import { Link } from "react-router-dom";
import { IconPencil } from "@tabler/icons-react";
import { ActsAs } from "../ActsAs";
import { ProvenanceEdit } from "../provenanceHeaders";
import { StrictIssuesEdit } from "../sizing";
import { AssigneeField, ParentField } from "../GoalFields";
import { changeLink } from "../changeLink";
import { parallelLabel } from "../parallel";
import { api, type Goal } from "../../../api";
import { Facts, when } from "../../../components/ui";
import type { GoalTabProps } from "./types";
import { useData } from "../../../data";

// A value shown as text, with the pencil that opens Change goal at step 4. A goal that has ended has none.
function Pencilled({ goalId, what, open, children }: { goalId: string; what: string; open: boolean; children: ReactNode }) {
  return (
    <Group gap="xs" wrap="nowrap" align="flex-start">
      {children}
      {open && (
        <ActionIcon component={Link} to={changeLink(goalId, 4)} variant="subtle" size="sm" aria-label={`Change ${what}`}>
          <IconPencil size={14} />
        </ActionIcon>
      )}
    </Group>
  );
}

// The goal's other settings, open. What it is made of, its budget and its start are in About this goal (GoalSummary).
export function SettingsTab({ goal, open, saveField }: GoalTabProps) {
  const systemParallel = useData(api.limits()).data?.max_parallel ?? null;
  return (
    <div id="goal-settings-body" data-testid="goal-settings">
      <Facts
        items={[
          ["Assignee", <AssigneeField goal={goal} />],
          // Only Jira has a parent setting.
          ...(goal.tracker === "jira" ? [["Parent", <ParentField goal={goal} />] as [string, ReactNode]] : []),
          ["GitHub access", <ActsAs goal={goal} readOnly={!open} />],
          ["Priority", (
            <Pencilled goalId={goal.id} what="priority" open={open}>
              <Text size="sm">
                {goal.priority} <Text span size="sm" c="dimmed">A goal with a higher number runs first.</Text>
              </Text>
            </Pencilled>
          )],
          ["Parallel tasks", (
            <Pencilled goalId={goal.id} what="parallel tasks" open={open}>
              <Text size="sm">{parallelLabel(goal.max_parallel, systemParallel)}</Text>
            </Pencilled>
          )],
          ["Don't start incomplete issues", <StrictIssuesEdit goal={goal} readOnly={!open} save={(fields) => saveField(fields as Partial<Goal>)} />],
          ["Mark new files with their run", <ProvenanceEdit goal={goal} readOnly={!open} save={(fields) => saveField(fields as Partial<Goal>)} />],
          ["Created", <Text size="sm">{goal.created_by}, {when(goal.created_at)}</Text>],
          ...(goal.closed_at ? [[goal.status === "met" ? "Met" : "Ended", <Text size="sm">{when(goal.closed_at)}</Text>] as [string, ReactNode]] : []),
        ]}
      />
    </div>
  );
}
