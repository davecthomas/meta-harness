// Created by the meta-harness in run t-470050facff9:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { useEffect, useMemo, useState } from "react";
import { Text } from "@mantine/core";
import type { Goal } from "../../api";
import { planningElapsed, useClock, usePlanningStart } from "./planClock";

type Running = Pick<Goal, "id" | "status" | "running_seconds" | "running_since" | "running_as_of">;

const two = (n: number) => String(n).padStart(2, "0");

// "1h 42m 08s" for a goal still going, "3h 12m" for one that ended: whole seconds, never negative.
export function formatRunning(seconds: number, ended = false): string {
  const total = Math.max(0, Math.floor(seconds));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (ended) return h ? h + "h " + two(m) + "m" : m ? m + "m" : s + "s";
  return h ? h + "h " + two(m) + "m " + two(s) + "s" : m + "m " + two(s) + "s";
}

// How long the goal has been running, from the planner's figure. The count adds only the time that has passed
// on this page since it read the goal, measured with the page's own clock against itself, so a clock that is
// hours off changes nothing. Nothing shows when the planner gave no figure.
export function RunningTimer({ goal }: { goal: Running }) {
  const { running_seconds: base, running_since: since, running_as_of: asOf, status } = goal;
  const ended = status === "met" || status === "canceled";
  const counting = base != null && !!since && !ended;
  // The moment this page took each new figure in.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const readAt = useMemo(() => Date.now(), [base, since, asOf]);
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!counting) return;
    setNow(Date.now());
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [counting, readAt]);
  // A goal being planned counts from the start and the tick that the "Planning for" line reads.
  const asked = usePlanningStart(goal.id);
  const tick = useClock();
  if (status === "planning" && asked) {
    return <TimerText label="Time the goal has been planning" text={formatRunning(planningElapsed(asked, tick) / 1000)} />;
  }
  if (base == null) return null;
  const seconds = counting ? base + Math.max(0, now - readAt) / 1000 : base;
  const label = ended ? "Time the goal took" : status === "paused" ? "Time the goal ran before it paused" : "Time the goal has been running";
  return <TimerText label={label} text={ended ? "Took " + formatRunning(seconds, true) : formatRunning(seconds)} />;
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
