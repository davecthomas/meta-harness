// Created by the meta-harness in run t-0390fb18f7ff:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { IconEye, IconFileDescription, IconHeartbeat, IconListCheck, IconWriting } from "@tabler/icons-react";
import type { GoalTypeShown } from "../api";

// Where the goal's work comes from: issues that exist, a document, what the operator describes, a label to watch, or
// the Self-healing system, a watch of System health's label that the card sets up (planner/self_healing.py). Each is
// a goal type's name (planner/goal_types.py), the value it has in the address (?from=).
export type Source = "issues" | "spec" | "describe" | "watch" | "self_healing";
// What the console keeps of each start: its icon. Its label, its words and whether it is for sysadmins come with the
// list of goal types (GET /v1/goals/types), from the planner's said.py. label and sysadmin here are only for until the
// list is read, or when it cannot be (cardsOf): tests/planner/test_goal_types_console.py holds them to the planner's.
const KEPT: Record<Source, { icon: typeof IconListCheck; label: string; sysadmin?: boolean }> = {
  issues: { icon: IconListCheck, label: "Issues that already exist" },
  spec: { icon: IconFileDescription, label: "A document" },
  describe: { icon: IconWriting, label: "I'll describe it" },
  watch: { icon: IconEye, label: "Watch a label" },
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
// Step 1's cards: one for each goal type the planner serves, in its order. A type this console has no start for is
// left out, since the form knows only its own (OFFERS). Until the list is read, or when it cannot be, each start with
// its label and no words. A planner from before the cards, which a deploy runs for a few seconds beside this console,
// serves a type with no label or words: the card shows the label kept here.
export function cardsOf(types: readonly GoalTypeShown[] | null | undefined): Card[] {
  if (!types) return (Object.keys(KEPT) as Source[]).map((value) => ({ value, label: KEPT[value].label, says: "", icon: KEPT[value].icon, sysadmin: !!KEPT[value].sysadmin }));
  return types.flatMap((kind) => (isSource(kind.name) ? [{ value: kind.name, label: kind.label || KEPT[kind.name].label, says: kind.says ?? "", icon: KEPT[kind.name].icon, sysadmin: kind.sysadmin }] : []));
}
// New goal with the Self-healing system card picked, for a page that offers to start its goal.
export const SELF_HEALING_START = "/goals/new?from=self_healing&step=4";
// The cards a person may start from: a sysadmin's cards only for a sysadmin.
export const cardsFor = (cards: readonly Card[], sysadmin: boolean): Card[] => cards.filter((c) => sysadmin || !c.sysadmin);

// The choices a start shows besides what the goal is made of. The form shows each one only where its start offers
// it, and the goal sends it only then: what the person cannot see is never sent. The person's choice stays in the
// form, so going back to a start that offers it shows it as they left it.
// more: what More holds (plan review, priority, parallel tasks, allowed overage). A watching goal asks only for a
// budget per month, and the server decides the rest. The Self-healing system asks for the same, and the card sets
// what Watch a label asks for in steps 2 and 3.
// stop_after: the stage the goal stops after, for a start whose goal has more stages than plan and build (a document
// is reviewed first). plan_only: the switch that stops a goal after its plan, for every other start that plans.
export type Offered = "plan_only" | "stop_after" | "start_after" | "more" | "epic";
const OFFERS: Record<Source, readonly Offered[]> = {
  issues: ["plan_only", "start_after", "more"],
  spec: ["stop_after", "start_after", "more", "epic"],
  describe: ["plan_only", "start_after", "more", "epic"],
  watch: [],
  self_healing: [],
};
export const offers = (source: Source | null, choice: Offered): boolean => !!source && OFFERS[source].includes(choice);
