// Created by the meta-harness in run t-0dc1dc0e11de:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { useState } from "react";
import { Button, Stack, Text } from "@mantine/core";
import { GoalSpend } from "../GoalSpend";
import { BudgetRow, budgetWords, spentOf } from "../budget";
import { goalTitle } from "../../../api";
import { usd } from "../../../money";
import type { GoalTabProps } from "./types";

// The goal's budget and what its runs have spent, with the window that says where the money went. A need about
// the budget opens here (goal-budget), where the budget is raised.
export function SpendTab({ goal, open, spentNow, saveField }: GoalTabProps) {
  const [opened, setOpened] = useState(false);
  const spent = spentNow ?? spentOf(goal);
  const words = budgetWords(goal, spentNow);
  return (
    <Stack gap="sm" align="flex-start" data-testid="goal-spend-tab">
      <Stack gap="xs" id="goal-budget">
        <Text size="sm" data-testid="goal-budget-line">
          {usd(spent)} spent{goal.max_usd ? ` of a ${usd(goal.max_usd)} budget` : ", no budget"}
          {words && `: ${words}`}
        </Text>
        <BudgetRow goal={goal} readOnly={!open} save={saveField} />
      </Stack>
      <Button variant="default" onClick={() => setOpened(true)}>Where the money went</Button>
      <GoalSpend goalId={goal.id} goalName={goalTitle(goal)} opened={opened} onClose={() => setOpened(false)} />
    </Stack>
  );
}
