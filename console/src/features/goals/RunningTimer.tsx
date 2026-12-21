// Created by the meta-harness in run t-470050facff9:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { useMemo } from "react";
import { Text } from "@mantine/core";
import type { Goal } from "../../api";
import { useNow } from "../../clock";
import { duration, stopwatch } from "../../display";

type Running = Pick<Goal, "id" | "status" | "running_seconds" | "running_since" | "running_as_of" | "ending">;

// How long the goal has been running, from the planner's figure. The count adds only the time that has passed
// on this page since it read the goal, measured with the page's own clock against itself, so a clock that is
// hours off changes nothing. Nothing shows when the planner gave no figure, or when nothing has run yet: a goal
// saved and not started showed "0 min 00 s". A goal that stopped after the stage its owner set it to stop after
// (`ending`) says it stopped there, not that it paused.
export function RunningTimer({ goal }: { goal: Running }) {
  const { running_seconds: base, running_since: since, running_as_of: asOf, status } = goal;
  const ended = status === "met" || status === "canceled";
  const counting = base != null && !!since && !ended;
  // The moment this page took each new figure in.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const readAt = useMemo(() => Date.now(), [base, since, asOf]);
  const now = useNow(counting);
  if (base == null || (base === 0 && !counting)) return null;
  const seconds = counting ? base + Math.max(0, now - readAt) / 1000 : base;
  const paused = goal.ending ? "Time the goal ran before it stopped" : "Time the goal ran before it paused";
  const label = ended ? "Time the goal took" : status === "paused" ? paused : "Time the goal has been running";
  // A goal still going counts by the second; one that ended says its two largest units.
  return <TimerText label={label} text={ended ? `Took ${duration(seconds * 1000)}` : stopwatch(seconds * 1000)} />;
}

// The group's name says what is measured. The text inside is plain, so a reader gets it on request, not every second.
function TimerText({ label, text }: { label: string; text: string }) {
  return (
    <Text
      component="div"
      role="group"
      aria-label={label}
      data-testid="running-timer"
      size="sm"
      c="dimmed"
      ff="monospace"
      style={{ fontVariantNumeric: "tabular-nums", whiteSpace: "nowrap", flex: "0 1 auto", minWidth: 0 }}
    >
      {text}
    </Text>
  );
}
