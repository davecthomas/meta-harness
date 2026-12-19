// Created by the meta-harness in run t-0390fb18f7ff:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { IconEye, IconFileDescription, IconHeartbeat, IconListCheck, IconWriting } from "@tabler/icons-react";

// Where the goal's work comes from: issues that exist, a spec or an epic, what the operator describes, a label to
// watch, or the Self-healing system, a watch of System health's label that the card sets up (planner/self_healing.py).
export type Source = "issues" | "spec" | "describe" | "watch" | "self_healing";
// sysadmin: only a sysadmin sees the card, and only a sysadmin may start its goal.
export const SOURCES: { value: Source; label: string; says: string; icon: typeof IconListCheck; sysadmin?: boolean }[] = [
  { value: "issues", label: "Issues that already exist", says: "Muxxy works on open issues as they are. With a label, issues that get the label later join too, until the goal is met. Choose them by label, pick them by hand, or use the ones assigned to Muxxy.", icon: IconListCheck },
  { value: "spec", label: "A spec or an epic", says: "A planner splits a document or an epic into tasks. Planning costs money. You approve the plan before any task runs.", icon: IconFileDescription },
  { value: "describe", label: "I'll describe it", says: "A planner splits your description into tasks. Planning costs money. You approve the plan before any task runs.", icon: IconWriting },
  { value: "watch", label: "Watch a label", says: "Muxxy takes in each open issue with a label, now and later, and plans and fixes it. The goal stays open after its issues close. You set a budget for each month.", icon: IconEye },
  { value: "self_healing", label: "Self-healing system", says: "Muxxy fixes the problems System health finds in Muxxy itself, and tests that each fix worked.", icon: IconHeartbeat, sysadmin: true },
];
// The value a source has in the address (?from=), the server's name for the preset included.
export const isSource = (value: string | null): value is Source => SOURCES.some((s) => s.value === value);
// New goal with the Self-healing system card picked, for a page that offers to start its goal.
export const SELF_HEALING_START = "/goals/new?from=self_healing&step=4";
// The sources a person may start from: a sysadmin's cards only for a sysadmin.
export const sourcesFor = (sysadmin: boolean) => SOURCES.filter((s) => sysadmin || !s.sysadmin);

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
