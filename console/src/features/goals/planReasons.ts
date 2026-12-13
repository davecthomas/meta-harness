import type { PlanItem, PlanReasonKind } from "./api";

// The words each kind of reason starts with where a person reads it, as the planning prompt has the planner write
// them (config/prompts/plan-goal.txt). The planner keeps the kind apart from the reason's words, so that its writing
// pass can reword them, and a page puts the opening back in front.
const OPENINGS: Record<Exclude<PlanReasonKind, "">, string> = {
  person: "Needs a person:",
  already_done: "Already done:",
  same_work: "Same work as",
  other_repo: "In another repo:",
};

// The words a reason is shown with before its own: its kind's opening, for an issue the plan leaves out. Empty for
// no kind, and for an issue the plan runs or splits.
export function opening(item: Pick<PlanItem, "decision" | "kind">): string {
  return item.decision === "leave_out" && item.kind ? OPENINGS[item.kind] : "";
}

// A decision's reason as a person reads it: its kind's opening, then its words.
export function reasonShown(item: Pick<PlanItem, "decision" | "kind" | "reason">): string {
  return [opening(item), (item.reason ?? "").trim()].filter(Boolean).join(" ");
}
