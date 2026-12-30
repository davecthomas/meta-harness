// Created by the meta-harness in run t-0390fb18f7ff:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { IconEye, IconFileDescription, IconGitPullRequest, IconHeartbeat, IconListCheck, IconWriting } from "@tabler/icons-react";
import type { GoalTypeShown } from "../api";

// Where the goal's work comes from: issues that exist, a document, what the operator describes, a label to watch, a
// pull request Muxxy reviews and fixes (planner/pull_request_goal.py), or the Self-healing system, a watch of System
// health's label that the card sets up (planner/self_healing.py). Each is a goal type's name (planner/goal_types.py),
// the value it has in the address (?from=).
export type Source = "issues" | "spec" | "describe" | "watch" | "pull_request" | "self_healing";
// What the console keeps of each start: its icon. Its label, its words and whether it is for sysadmins come with the
// list of goal types (GET /v1/goals/types), from the planner's said.py. label and sysadmin here are only for until the
// list is read, or when it cannot be (cardsOf): tests/planner/test_goal_types_console.py holds them to the planner's.
const KEPT: Record<Source, { icon: typeof IconListCheck; label: string; sysadmin?: boolean }> = {
  issues: { icon: IconListCheck, label: "Issues that already exist" },
  spec: { icon: IconFileDescription, label: "A document" },
  describe: { icon: IconWriting, label: "I'll describe it" },
  watch: { icon: IconEye, label: "Watch a label" },
  pull_request: { icon: IconGitPullRequest, label: "A pull request" },
  self_healing: { icon: IconHeartbeat, label: "Self-healing system", sysadmin: true },
};
// A card in step 1. says: what it says under its label, "" until the list is read.
export interface Card {
  value: Source;
  label: string;
  says: string;
  icon: typeof IconListCheck;
  // Only a sysadmin sees the card, and only a sysadmin may start its goal.
  sysadmin: boolean;
}
// The value a source has in the address (?from=), the server's name for the preset included.
export const isSource = (value: string | null | undefined): value is Source => !!value && Object.hasOwn(KEPT, value);
// Step 1's cards: one for each goal type the planner serves, in its order, with its label and words. A type this
// console has no start for is left out, since the form knows only its own (OFFERS). Until the list is read, or when it
// cannot be, each start with its label and no words.
export function cardsOf(types: readonly GoalTypeShown[] | null | undefined): Card[] {
  if (!types) return (Object.keys(KEPT) as Source[]).map((value) => ({ value, label: KEPT[value].label, says: "", icon: KEPT[value].icon, sysadmin: !!KEPT[value].sysadmin }));
  return types.flatMap((kind) => (isSource(kind.name) ? [{ value: kind.name, label: kind.label, says: kind.says, icon: KEPT[kind.name].icon, sysadmin: kind.sysadmin }] : []));
}
// New goal with the Self-healing system card picked, for a page that offers to start its goal.
export const SELF_HEALING_START = "/goals/new?from=self_healing&step=4";
// The cards a person may start from: a sysadmin's cards only for one who changes the goals Muxxy runs on itself (the
// access table's system_goal area), which is a sysadmin.
export const cardsFor = (cards: readonly Card[], startsSystemGoals: boolean): Card[] => cards.filter((c) => startsSystemGoals || !c.sysadmin);

// The choices a start shows besides what the goal is made of. The form shows each one only where its start offers
// it, and the goal sends it only then: what the person cannot see is never sent. The person's choice stays in the
// form, so going back to a start that offers it shows it as they left it.
// more: what More holds (plan review, priority, parallel tasks, allowed overage). A watching goal asks only for a
// budget per month, and the server decides the rest. The Self-healing system asks for the same, and the card sets
// what Watch a label asks for in steps 2 and 3.
// Stop after is not here: it offers what the goal's type may stop after, as the planner serves it (useGoalForm).
export type Offered = "start_after" | "more" | "epic";
const OFFERS: Record<Source, readonly Offered[]> = {
  issues: ["start_after", "more"],
  spec: ["start_after", "more", "epic"],
  describe: ["start_after", "more", "epic"],
  watch: [],
  pull_request: ["start_after"],
  self_healing: [],
};
export const offers = (source: Source | null, choice: Offered): boolean => !!source && OFFERS[source].includes(choice);

// Each step's question, by its number in the address (?step=). Steps 2 and 3 ask by what the goal starts from.
export function questionOf(step: number, source: Source | null): string {
  if (step === 1) return "What does the goal start from?";
  if (step === 2) return source === "pull_request" ? "Which repository?" : "Which repositories and issue tracker?";
  if (step === 4) return "How should it run?";
  const made: Partial<Record<Source, string>> = { watch: "Which label?", issues: "Which issues?", spec: "Which document?", pull_request: "Which pull request?" };
  return (source && made[source]) || "What should it do?";
}

// Whether a card cannot be picked yet: a goal over issues needs an issue tracker that is set up.
export const blocked = (source: Source, trackersRead: boolean, hasTracker: boolean): boolean => source === "issues" && trackersRead && !hasTracker;
