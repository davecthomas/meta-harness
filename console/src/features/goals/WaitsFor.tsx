// Created by the meta-harness in run t-df9bb3bc3db7:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { List, Stack, Text } from "@mantine/core";
import type { Goal } from "../../api";
import { startsWhen } from "./goalsToWaitFor";

const ENDED: Record<string, string> = { met: "met", canceled: "canceled" };

// What a waiting goal waits for: the goals it starts after, each ended one marked met or canceled, and the
// issues it takes when they end. Nothing for a goal that waits for none.
export function WaitsFor({ goal }: { goal: Goal }) {
  const waits = goal.waits_for ?? [];
  if (!waits.length) return null;
  const pending = goal.start_after_pending ?? [];
  return (
    <Stack gap={4} data-testid="waits-for">
      <Text size="sm" fw={600}>{startsWhen(waits.map((w) => w.title || w.id))}</Text>
      <List size="sm" spacing={2}>
        {waits.map((w) => (
          <List.Item key={w.id}>
            {w.title || w.id}
            {ENDED[w.status] ? ` (${ENDED[w.status]})` : ""}
          </List.Item>
        ))}
      </List>
      {pending.length > 0 && (
        <Text size="sm" c="dimmed">When they end, the goal takes {pending.length === 1 ? "this issue" : "these issues"}: {pending.join(", ")}.</Text>
      )}
    </Stack>
  );
}
