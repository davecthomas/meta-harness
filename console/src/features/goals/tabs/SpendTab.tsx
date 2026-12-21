// Created by the meta-harness in run t-0dc1dc0e11de:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { Stack, Text } from "@mantine/core";
import { GoalSpend } from "../GoalSpend";
import { BudgetRow, budgetOf, spentOf } from "../budget";
import { money } from "../../../display";
import { budgetUnit, perMonth } from "../watch";
import type { GoalTabProps } from "./types";

// The goal's budget and what its runs have spent, with the breakdown of where the money went. A need about
// the budget opens here (goal-budget), where the budget is raised.
export function SpendTab({ goal, changes, spentNow }: GoalTabProps) {
  const spent = perMonth(goal) ? spentOf(goal) : (spentNow ?? spentOf(goal));
  const words = budgetOf(goal).words;
  return (
    <Stack gap="sm" data-testid="goal-spend-tab">
      <Stack gap="xs" id="goal-budget">
        <Text size="sm" data-testid="goal-budget-line">
          {money(spent)} spent{perMonth(goal) ? " this month" : ""}{goal.max_usd ? ` of a ${money(goal.max_usd)} budget${budgetUnit(goal)}` : ", no budget"}
          {words && `: ${words}`}
        </Text>
        <BudgetRow goal={goal} readOnly={!changes} />
      </Stack>
      <GoalSpend goalId={goal.id} unit={budgetUnit(goal)} />
    </Stack>
  );
}
