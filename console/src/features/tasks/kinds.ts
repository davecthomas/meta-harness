// Created by the meta-harness in run t-7bf226cab0f6:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import {
  IconBan, IconChecks, IconCircleCheck, IconCircleX, IconClock, IconCloudOff, IconEye, IconFlag, IconGitMerge, IconGitPullRequest, IconPlayerPause, IconPlayerPlay, IconPlayerStop, IconSitemap,
  IconTag,
} from "@tabler/icons-react";
import type { CheckOutcome, Step } from "./path";

// What a box is for, as the reader tells boxes apart: the path's step kind, with a planner's run and the two
// ways a task ends split out, so no two kinds share an icon or a color.
export type BoxKind =
  | "wait" | "parked" | "run" | "planner" | "review" | "pull_request" | "checks" | "merged" | "merge_checks" | "shipped" | "canceled"
  | "closed" | "outside";

export const BOX_KINDS: BoxKind[] = [
  "wait", "parked", "run", "planner", "review", "pull_request", "checks", "merged", "merge_checks", "shipped", "canceled", "closed", "outside",
];

export const KIND_ICONS: Record<BoxKind, typeof IconClock> = {
  wait: IconClock, parked: IconPlayerPause, run: IconPlayerPlay, planner: IconSitemap, review: IconEye, pull_request: IconGitPullRequest,
  checks: IconChecks, merged: IconGitMerge, merge_checks: IconCircleCheck, shipped: IconTag, canceled: IconBan, closed: IconFlag,
  // A system outside Muxxy is down: the cloud-off mark every page uses for it (components/Outside.tsx).
  outside: IconCloudOff,
};

// One color per kind. None is teal, red, yellow or gray (how a step went) or blue (Now). Mid shades, which read
// on the dark and the light theme alike.
const theme = (name: string): string => "var(--mantine-color-" + name + "-6)";
export const KIND_COLORS: Record<BoxKind, string> = {
  wait: theme("orange"), parked: "#8b5e83", run: theme("violet"), planner: theme("grape"), review: theme("pink"),
  pull_request: theme("indigo"), checks: theme("cyan"), merged: theme("green"), merge_checks: theme("lime"),
  // A burnt amber, the color of a release's tag.
  shipped: "#b45309",
  canceled: "#a0522d", closed: "#6b7a1f",
  // A slate gray, calm on both themes: an outage asks nothing of anyone.
  outside: "#64748b",
};

// The kind of a step's box. planner: the step is a run of a planner task.
export function boxKind(step: Pick<Step, "kind" | "title">, planner = false): BoxKind {
  if (step.kind === "end") return step.title === "Canceled" ? "canceled" : "closed";
  // A planning task's own steps are the planner's work.
  if (step.kind === "planning") return "planner";
  if (step.kind === "run" && planner) return "planner";
  return step.kind;
}

// How a checks round ended, as an icon: a failure and a stop each have their own mark, so a failed round never
// looks like a pass.
export const OUTCOME_ICONS: Record<Exclude<CheckOutcome, "passed">, typeof IconClock> = { failed: IconCircleX, stopped: IconPlayerStop };

// The icon of a step's box. A checks box follows how its round ended; a passed or unfinished round, and every other
// kind, keeps the kind's own icon. The diagram and the list both draw it from here.
export function boxIcon(step: Pick<Step, "kind" | "title" | "outcome">, planner = false): typeof IconClock {
  const kind = boxKind(step, planner);
  if ((kind === "checks" || kind === "merge_checks") && step.outcome && step.outcome !== "passed") return OUTCOME_ICONS[step.outcome];
  return KIND_ICONS[kind];
}
