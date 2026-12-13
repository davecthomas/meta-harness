// Created by the meta-harness in run t-4c0cc5dcd7dd:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { Stack, Text } from "@mantine/core";
import { IssueLink } from "../../../components/ui";
import type { LabeledIssue } from "./useGoalForm";

const SHOWN = 8;

// What the goal's label brings in: its open issues in the goal's repos, by title. Issues another goal holds
// are listed apart, since this goal will not get them.
export function LabelIssues({ label, issues }: { label: string; issues: LabeledIssue[] | null }) {
  if (!label.trim() || issues === null) return null;
  const free = issues.filter((i) => !i.held_by);
  const held = issues.length - free.length;
  // The label field already says no open issue has it; this says only what then happens.
  if (!issues.length) return <Text size="sm" c="dimmed">Issues given this label later join the goal.</Text>;
  return (
    <Stack gap={4} data-testid="label-issues">
      <Text size="sm" fw={600}>
        {free.length} open {free.length === 1 ? "issue" : "issues"} with this label{held ? `, and ${held} more that another goal already has` : ""}
      </Text>
      {free.slice(0, SHOWN).map((i) => (
        <Text key={i.ref} size="sm">
          {i.title} <IssueLink issueRef={i.ref} mono />
        </Text>
      ))}
      {free.length > SHOWN && <Text size="xs" c="dimmed">and {free.length - SHOWN} more</Text>}
      <Text size="sm" c="dimmed">The goal works on every open issue with this label, including issues labeled later. Use Pick issues to add others.</Text>
    </Stack>
  );
}
