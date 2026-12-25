// Created by Muxxy in run t-e79beecc7b68:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import type { PlanDraft } from "../../api";
import { money } from "../../display";
import { stagesOf } from "./GoalPlan";

export type Grouping = "stage" | "repo";

// A group of the plan's new tasks: its heading, its tasks and the most they may spend (null when not known).
export interface PlanGroup {
  key: string;
  name: string;
  drafts: PlanDraft[];
  limit: string | null;
}

// Whether the tasks are in more than one repo, which is when the choice of grouping is offered.
export function inManyRepos(drafts: PlanDraft[]): boolean {
  return new Set(drafts.map((d) => d.repo)).size > 1;
}

// The grouping the address asks for. One repo, or no ask, groups by stage.
export function groupingOf(param: string | null, drafts: PlanDraft[]): Grouping {
  return param === "repo" && inManyRepos(drafts) ? "repo" : "stage";
}

// The drafts of the saved plan that are the same here: a task added or edited and not yet saved is not among them.
function sameAsSaved(draft: PlanDraft, saved: PlanDraft[]): boolean {
  const was = saved.find((d) => d.draft_id === draft.draft_id);
  return !!was && JSON.stringify({ ...was, size: undefined, limit_usd: undefined }) === JSON.stringify({ ...draft, size: undefined, limit_usd: undefined });
}

// The sum of the tasks' limits, in cents, or null when any task is unsized: it has no limit, or it is unsaved.
export function limitOf(drafts: PlanDraft[], saved: PlanDraft[]): string | null {
  let cents = 0;
  for (const draft of drafts) {
    const was = saved.find((d) => d.draft_id === draft.draft_id);
    const limit = was?.limit_usd;
    if (!sameAsSaved(draft, saved) || limit === undefined || limit === null || limit === "") return null;
    const value = Number(limit);
    if (!Number.isFinite(value)) return null;
    cents += Math.round(value * 100);
  }
  return drafts.length ? money(cents / 100) : null;
}

// The new tasks as groups, by stage or by repo. saved: the saved version's drafts, which hold the limits.
export function groupsOf(drafts: PlanDraft[], by: Grouping, saved: PlanDraft[]): PlanGroup[] {
  if (by === "stage") return stagesOf(drafts).map((stage, n) => ({ key: `stage-${n + 1}`, name: `Stage ${n + 1}`, drafts: stage, limit: limitOf(stage, saved) }));
  const repos = new Map<string, PlanDraft[]>();
  for (const draft of drafts) repos.set(draft.repo, [...(repos.get(draft.repo) ?? []), draft]);
  return [...repos].map(([repo, list]) => ({ key: `repo-${repo}`, name: repo, drafts: list, limit: limitOf(list, saved) }));
}

// The stage number of each task, for a row shown under a repo.
export function stageNumbers(drafts: PlanDraft[]): Map<string, number> {
  const numbers = new Map<string, number>();
  stagesOf(drafts).forEach((stage, n) => stage.forEach((d) => numbers.set(d.draft_id, n + 1)));
  return numbers;
}
