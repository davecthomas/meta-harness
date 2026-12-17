import { Said } from "../../components/Said";
import { Alert } from "@mantine/core";
import { IconHandStop } from "@tabler/icons-react";
import type { GoalStanding as Standing } from "../../api";
import { heldBy, WaitsOnOutside } from "../../components/Outside";
import { GOAL_BUDGET_NEEDS, type Need } from "./needActions";

// A goal that is going nowhere says so at the top of its page, in the one sentence the planner serves for its
// standing (planner/goal_standing.py). The planner reads that standing from the goal's needs, the one list, so it
// waits on you exactly when the list below asks for something: each item there says what to do. A goal that is
// moving, held (its status already says that) or done shows nothing here. One an outside system holds says that,
// calmly.

// The needs another part of the page says in full: the plan's, in the planner's panel, and the budget's, in
// the budget alert.
const SAID_ELSEWHERE: string[] = ["approve_plan", "fix_plan", "answer_plan", "accept_fix", ...GOAL_BUDGET_NEEDS];

export function GoalStanding({ standing, needs = [] }: { standing: Standing | null | undefined; needs?: Pick<Need, "action">[] }) {
  const system = heldBy({ standing });
  if (system) return <Alert color="gray" variant="light" mb="md" data-testid="goal-waits-outside"><WaitsOnOutside system={system} /></Alert>;
  if (!standing || standing.state !== "needs_you") return null;
  // Every need is one another part of the page says in full: that part is the one to read.
  if (needs.length > 0 && needs.every((need) => SAID_ELSEWHERE.includes(need.action ?? ""))) return null;
  return (
    <Alert color="orange" title="This goal needs you" icon={<IconHandStop size={18} />} mb="md" data-testid="goal-standing">
      {standing.said ? <Said served={standing.said} /> : <><Said raw={standing.reason} inline /> <Said raw={standing.ask} inline /></>}
    </Alert>
  );
}
