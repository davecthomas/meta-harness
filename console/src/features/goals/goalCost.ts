import type { Goal } from "../../api";
import { budgetOf } from "./budget";
import { money, percent } from "../../display";

// A goal's cost against its budget, for the Goals page: what it has cost, how much of its budget that is, and
// the words for where it stands, as its goal page would say them.

export type CostRow = Pick<
  Goal,
  "id" | "status" | "max_usd" | "budget_mode" | "budget_block_at" | "budget_state" | "budget_alert" | "spent_usd" | "cost_usd" | "cost_unknown" | "created_at"
>;

export const costOf = (goal: CostRow): number | null => (goal.cost_usd == null ? null : Number(goal.cost_usd));

// Whether the goal's spend is its owner's alone: the planner leaves every spend field out of a teammate's goal for a
// Muxxy dev (owners.SPEND_HIDDEN), its budget among them, which every other goal carries, if only as null. Each page
// then draws nothing for its spend, never $0.
export const spendHidden = (goal: Pick<Goal, "max_usd">): boolean => goal.max_usd === undefined;

// How much of the budget the goal has used, in percent (past 100 when over), or null with no budget or no cost.
export function usedPercent(goal: CostRow): number | null {
  const cost = costOf(goal);
  if (!goal.max_usd || cost === null || Number(goal.max_usd) <= 0) return null;
  return (100 * cost) / Number(goal.max_usd);
}

// The words under the budget: "12% used", "over by $4.10", "stopped at its budget", or "no budget".
export function budgetLine(goal: CostRow): string {
  if (!goal.max_usd) return "no budget";
  const cost = costOf(goal);
  if (cost === null) return "used: unknown";
  if (budgetOf(goal).state === "blocked") return "stopped at its budget";
  const over = cost - Number(goal.max_usd);
  if (over > 0) return `over by ${money(over)}`;
  return `${percent(usedPercent(goal) ?? 0)} used`;
}

// What the listed goals cost together, how many costs could not be read, and their budgets together when
// every one has a budget. A goal whose spend is its owner's alone (spendHidden) counts in none of them: hidden says
// how many those are.
export function totals(listed: CostRow[]): { cost: number; unknown: number; budget: number | null; hidden: number } {
  const goals = listed.filter((g) => !spendHidden(g));
  const known = goals.filter((g) => costOf(g) !== null);
  return {
    cost: known.reduce((sum, g) => sum + (costOf(g) ?? 0), 0),
    unknown: goals.length - known.length,
    budget: goals.length && goals.every((g) => g.max_usd) ? goals.reduce((sum, g) => sum + Number(g.max_usd), 0) : null,
    hidden: listed.length - goals.length,
  };
}
