// Created by the meta-harness in run t-cef73ca97377:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { Badge, Group, Text } from "@mantine/core";
import { IconEye, IconEyeOff } from "@tabler/icons-react";
import { CommandButton } from "../../components/CommandButton";
import type { Goal } from "../../api";
import { GOAL } from "./goalCommands";
import { labelRead } from "./watch";
import { dateTimeWithZone } from "../../display";

export const EVERY_REPO = "Every repo you can push to";

// What a watching goal watches, in which repos, and what it took in last. Stop watching lets the goal finish
// what it holds; a goal that stopped shows Watch again while it is open. Nothing for a goal that watches nothing.
// changes: the viewer may change the goal now (moves.ts), which the buttons need.
export function WatchLine({ goal, changes, onChanged }: { goal: Goal; changes: boolean; onChanged?: () => void }) {
  const watch = goal.watch;
  if (!watch) return null;
  const stopped = !!watch.stopped_at;
  const label = goal.label ?? "its label";
  const took = goal.took_in;
  const count = took?.last?.refs.length ?? 0;
  const held = took?.held ?? 0;
  const holds = `It holds ${held} ${held === 1 ? "issue" : "issues"}.`;
  // The line counts what the board holds. When the goal holds issues it never says it took in none, nor before the
  // page has read what it took in.
  const taken = !took
    ? ""
    : took.last
      ? ` Took in ${count} ${count === 1 ? "issue" : "issues"} on ${dateTimeWithZone(took.last.at)}.${held ? ` ${holds}` : ""}`
      : took.unread
        ? ` Could not read what it took in.${held ? ` ${holds}` : ""}`
        : held
          ? ` ${holds}`
          : labelRead(goal)
            ? " It has taken in no issues yet."
            : " It is reading the label's issues.";
  // The send names what it changes (goal, needs), so the store reads both again before the button is free.
  const given = { goal: goal.id };
  return (
    <Group gap="sm" mb="sm" wrap="wrap" data-testid="watch-line">
      <Badge variant="light" color={stopped ? "gray" : "blue"} tt="none" leftSection={stopped ? <IconEyeOff size={12} /> : <IconEye size={12} />}>
        {stopped ? "Stopped" : "Watching"}
      </Badge>
      <Text size="sm">
        {stopped ? `Stopped watching ${label}. The goal finishes the issues it holds.` : `Watching ${label}. Repos: ${watch.repos.length ? watch.repos.join(", ") : EVERY_REPO}.`}
        {!stopped && taken}
      </Text>
      {changes && !stopped && (
        <CommandButton command={GOAL.stop_watching} given={given} size="compact-xs" variant="default" doing="Stopping…" leftSection={<IconEyeOff size={14} />} onDone={onChanged} />
      )}
      {changes && stopped && (
        <CommandButton command={GOAL.watch} given={given} size="compact-xs" variant="default" doing="Starting…" leftSection={<IconEye size={14} />} onDone={onChanged} />
      )}
    </Group>
  );
}
