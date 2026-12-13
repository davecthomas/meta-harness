// Created by the meta-harness in run t-0390fb18f7ff:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { IconEye, IconFileDescription, IconListCheck, IconWriting } from "@tabler/icons-react";

// Where the goal's work comes from: issues that exist, a spec or an epic, or what the operator describes.
export type Source = "issues" | "spec" | "describe" | "watch";
export const SOURCES: { value: Source; label: string; says: string; icon: typeof IconListCheck }[] = [
  { value: "issues", label: "Issues that already exist", says: "Muxxy works on open issues as they are. Choose them by label, pick them by hand, or use the ones assigned to Muxxy.", icon: IconListCheck },
  { value: "spec", label: "A spec or an epic", says: "A planner splits a document or an epic into tasks. Planning costs money. You approve the plan before any task runs.", icon: IconFileDescription },
  { value: "describe", label: "I'll describe it", says: "A planner splits your description into tasks. Planning costs money. You approve the plan before any task runs.", icon: IconWriting },
  { value: "watch", label: "Watch a label", says: "Muxxy takes in each open issue with a label, now and later, and plans and fixes it. You set a budget for each month.", icon: IconEye },
];

// The choices a start shows besides what the goal is made of. The form shows each one only where its start offers
// it, and the goal sends it only then: what the person cannot see is never sent. The person's choice stays in the
// form, so going back to a start that offers it shows it as they left it.
// more: what More holds (plan review, priority, parallel tasks, allowed overage). A watching goal asks only for a
// budget per month, and the server decides the rest.
export type Offered = "plan_only" | "start_after" | "more" | "epic";
const OFFERS: Record<Source, readonly Offered[]> = {
  issues: ["plan_only", "start_after", "more"],
  spec: ["plan_only", "start_after", "more", "epic"],
  describe: ["plan_only", "start_after", "more", "epic"],
  watch: [],
};
export const offers = (source: Source | null, choice: Offered): boolean => !!source && OFFERS[source].includes(choice);
