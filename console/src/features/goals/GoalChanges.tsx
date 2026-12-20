// Created by the meta-harness in run t-6d2de2062421:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { Stack, Text } from "@mantine/core";
import type { GoalChange } from "../../api";
import { dateTimeWithZone } from "../../display";

// What people asked to change on the goal, oldest first: who asked, when, and the plan version that took it in.
export function GoalChanges({ changes }: { changes: GoalChange[] }) {
  if (changes.length === 0) return null;
  return (
    <Stack gap={6} my="md" data-testid="goal-changes">
      <Text size="xs" fw={650} c="dimmed" tt="uppercase" style={{ letterSpacing: 0.4 }}>Changes</Text>
      {changes.map((change, index) => (
        <Stack key={`${change.at}-${index}`} gap={2}>
          <Text size="sm" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{change.text}</Text>
          <Text size="xs" c="dimmed">
            {change.by}, {dateTimeWithZone(change.at)}.{" "}
            {change.plan_version === null ? "Waiting for the planning run" : `Plan version ${change.plan_version} took it in`}
          </Text>
        </Stack>
      ))}
    </Stack>
  );
}
