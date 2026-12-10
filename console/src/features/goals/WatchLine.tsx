// Created by the meta-harness in run t-cef73ca97377:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { Badge, Group, Text } from "@mantine/core";
import { IconEye, IconEyeOff } from "@tabler/icons-react";
import { ActionButton } from "../../components/ActionButton";
import { when } from "../../components/ui";
import type { Run } from "../../action";
import { api, type Goal } from "../../api";

export const EVERY_REPO = "Every repo you can push to";

// What a watching goal watches, in which repos, and what it took in last. Stop watching lets the goal finish
// what it holds; a goal that stopped shows Watch again while it is open. Nothing for a goal that watches nothing.
export function WatchLine({ goal, open, onChanged }: { goal: Goal; open: boolean; onChanged?: () => void }) {
  const watch = goal.watch;
  if (!watch) return null;
  const stopped = !!watch.stopped_at;
  const label = goal.label ?? "its label";
  const count = watch.last?.refs.length ?? 0;
  const set = (on: boolean) => async (run: Run) => {
    await run(api.setWatch(goal.id, on));
    // The send names what it changes (goal, needs), so the store reads both again before this button is free.
    onChanged?.();
  };
  return (
    <Group gap="sm" mb="sm" wrap="wrap" data-testid="watch-line">
      <Badge variant="light" color={stopped ? "gray" : "blue"} tt="none" leftSection={stopped ? <IconEyeOff size={12} /> : <IconEye size={12} />}>
        {stopped ? "Stopped" : "Watching"}
      </Badge>
      <Text size="sm">
        {stopped ? `Stopped watching ${label}. The goal finishes the issues it holds.` : `Watching ${label}. Repos: ${watch.repos.length ? watch.repos.join(", ") : EVERY_REPO}.`}
        {!stopped && (watch.last ? ` Took in ${count} ${count === 1 ? "issue" : "issues"} on ${when(watch.last.at)}.` : " It has taken in no issues yet.")}
      </Text>
      {open && !stopped && (
        <ActionButton size="compact-xs" variant="default" doing="Stopping…" leftSection={<IconEyeOff size={14} />} run={set(false)}>Stop watching</ActionButton>
      )}
      {open && stopped && (
        <ActionButton size="compact-xs" variant="default" doing="Starting…" leftSection={<IconEye size={14} />} run={set(true)}>Watch again</ActionButton>
      )}
    </Group>
  );
}
