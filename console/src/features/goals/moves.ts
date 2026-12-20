import type { Goal, GoalMove } from "../../api";

// The page's own moves, for a goal from a planner from before: it served none of them and no `mine`. During a deploy
// the page keeps the rule it had, so an owner's fields, follow-ups and Delete stay. Delete is offered only under
// Canceled (GoalsPage.tsx), where every goal has ended.
const BEFORE: Partial<Record<GoalMove, (goal: Pick<Goal, "ended">) => boolean>> = {
  change: (goal) => !goal.ended,
  follow_up: () => true,
  delete: (goal) => !!goal.ended,
};

// Whether the goal's row lists this move for the person viewing it (planner/goal_moves.py moves). Each control on the
// goal's page draws only then: the header's buttons by their own move, every field, pencil and plan or issue control
// by `change`, and What's left's buttons by `follow_up`. A sysadmin reading another user's goal is served none, so
// the page draws none of them, and the server holds each change to the same rule.
export function may(goal: Pick<Goal, "moves" | "mine" | "ended">, move: GoalMove): boolean {
  const before = goal.mine === undefined ? BEFORE[move] : undefined;
  return before ? before(goal) : !!goal.moves?.includes(move);
}
