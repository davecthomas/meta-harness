import type { Goal, GoalMove } from "../../api";

// Whether the goal's row lists this move for the person viewing it (planner/goal_moves.py moves). Each control on the
// goal's page draws only then: the header's buttons by their own move, every field, pencil and plan or issue control
// by `change`, and What's left's buttons by `follow_up`. A sysadmin reading another user's goal is served none, so
// the page draws none of them, and the server holds each change to the same rule.
export function may(goal: Pick<Goal, "moves">, move: GoalMove): boolean {
  return !!goal.moves?.includes(move);
}
