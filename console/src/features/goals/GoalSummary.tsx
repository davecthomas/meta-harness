// Created by the meta-harness in run t-d1e597046c17:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { type ReactNode } from "react";
import { ActionIcon, Badge, Group, Stack, Text, Title } from "@mantine/core";
import { Link } from "react-router-dom";
import { IconPencil } from "@tabler/icons-react";
import { trackerTitle, type Goal } from "../../api";
import { Facts, when } from "../../components/ui";
import { usd } from "../../money";
import { RepoMarker } from "../repos/RepoMarker";
import { AutonomyEdit } from "./GoalFields";
import { BudgetRow, spentOf } from "./budget";
import { changeLink, type ChangeStep } from "./changeLink";
import { LOCKED_SENTENCE } from "./steps/locked";
import { offers } from "./steps/sources";
import { valuesOf } from "./steps/useGoalForm";

// The step that holds the goal's label: step 3 where the label is what the goal is made of, step 4 for a start
// that keeps it under More (steps/RunsStep.tsx).
function labelStep(goal: Goal): ChangeStep {
  const source = valuesOf(goal).source;
  return offers(source, "more") && source !== "issues" ? 4 : 3;
}

// One row's value, with the pencil that opens the Change goal page at its step. A goal that has ended has none.
function Editable({ goalId, step, what, open, children }: { goalId: string; step: ChangeStep; what: string; open: boolean; children: ReactNode }) {
  return (
    <Group gap="xs" wrap="nowrap" align="flex-start" justify="space-between">
      <div style={{ minWidth: 0 }}>{children}</div>
      {open && (
        <ActionIcon component={Link} to={changeLink(goalId, step)} variant="subtle" size="sm" aria-label={`Change ${what}`}>
          <IconPencil size={14} />
        </ActionIcon>
      )}
    </Group>
  );
}

const noSave = (): Promise<void> => Promise.resolve();

// About this goal: what the goal is now, read-only. Each row's pencil opens the Change goal page at its step.
export function GoalSummary({ goal, open }: { goal: Goal; open: boolean }) {
  const fields = { goal, readOnly: true, save: noSave };
  const label = goal.label ? (
    <Badge variant="outline" tt="none" radius="sm">{goal.label}</Badge>
  ) : (
    <Text size="sm">{goal.spec ? "The spec" : "Picked issues"}</Text>
  );
  const tracker = Object.entries(goal.tracker_settings ?? {})
    .filter(([name]) => name !== "assignee" && name !== "parent")
    .map(([name, value]) => (name === "assigned" && value === "yes" ? ", takes the issues assigned to Muxxy" : `, ${name} ${value}`))
    .join("");
  return (
    <Stack gap="xs" data-testid="goal-summary">
      <Title order={2} size="h4">About this goal</Title>
      <Facts
        items={[
          [
            "Repos",
            <div id="goal-repos">
              <Editable goalId={goal.id} step={2} what="repos" open={open}>
                <Stack gap={2}>
                  {goal.repos.map((r) => (
                    <Stack key={r} gap={0}>
                      <Group gap={6} wrap="wrap">
                        <Text ff="monospace" size="sm">{r}</Text>
                        <RepoMarker repo={r} />
                      </Group>
                      {goal.repo_reasons?.[r] && <Text size="xs" c="dimmed">{goal.repo_reasons[r]}</Text>}
                    </Stack>
                  ))}
                </Stack>
              </Editable>
            </div>,
          ],
          [
            "Issues from",
            <Stack gap={2}>
              <Text size="sm">
                {trackerTitle(goal.tracker ?? "github")}
                {tracker}
              </Text>
              <Text size="sm" c="dimmed">{LOCKED_SENTENCE}</Text>
              <Editable goalId={goal.id} step={labelStep(goal)} what="label" open={open}>
                {label}
              </Editable>
            </Stack>,
          ],
          [
            "How much Muxxy does without asking",
            <Editable goalId={goal.id} step={4} what="how much Muxxy does without asking" open={open}>
              <AutonomyEdit {...fields} />
            </Editable>,
          ],
          [
            "Budget",
            <Editable goalId={goal.id} step={4} what="budget" open={open}>
              <Stack gap={2}>
                <Text size="sm">Spent {usd(spentOf(goal))}</Text>
                <BudgetRow {...fields} />
              </Stack>
            </Editable>,
          ],
          ["Started", <Text size="sm">{goal.started_at ? when(goal.started_at) : "Not started"}</Text>],
        ]}
      />
    </Stack>
  );
}
