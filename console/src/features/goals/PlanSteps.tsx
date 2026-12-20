// Created by the meta-harness in run t-d6e287836f92:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { Anchor, Badge, Group, Paper, Stack, Text } from "@mantine/core";
import { Link } from "react-router-dom";
import type { PlanStep } from "./api";

// What each step's standing is called, and its color.
const STANDING: Record<PlanStep["state"], { label: string; color: string }> = {
  done: { label: "Done", color: "teal" },
  working: { label: "Working", color: "blue" },
  waiting: { label: "Waiting on you", color: "orange" },
  next: { label: "Next", color: "gray" },
  not_reached: { label: "Not reached", color: "gray" },
};

// A goal not yet at its Plan stage has no plan to approve: its plan is these steps, up to the one it stops after
// (planner/plan_steps.py). A step with a task or a pull request links to it.
export function PlanSteps({ steps }: { steps: PlanStep[] }) {
  return (
    <Stack gap="xs" mb="md" data-testid="plan-steps">
      {steps.map((step, n) => {
        const standing = STANDING[step.state];
        return (
          <Paper key={step.stage} withBorder radius="md" p="sm" opacity={step.state === "not_reached" ? 0.6 : 1} data-testid={`plan-step-${step.stage}`}>
            <Group gap="xs" wrap="wrap">
              <Text fw={600} size="sm">{n + 1}. {step.label}</Text>
              <Badge variant="light" color={standing.color} tt="none" radius="sm">{standing.label}</Badge>
              {step.stop && <Badge variant="outline" tt="none" radius="sm">The goal stops after this</Badge>}
              {step.task_id && <Anchor component={Link} to={`/tasks/${step.task_id}`} size="sm">Open the task</Anchor>}
              {step.pr_url && <Anchor href={step.pr_url} target="_blank" rel="noreferrer" size="sm">Open the pull request</Anchor>}
            </Group>
          </Paper>
        );
      })}
    </Stack>
  );
}
