// Created by the meta-harness in run t-d1e597046c17:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { TIPS } from "../help/tips";
import { type ReactNode } from "react";
import { Anchor, Badge, Group, Stack, Text, Title } from "@mantine/core";
import { trackerTitle, type Goal } from "../../api";
import { Facts } from "../../components/ui";
import { dateTimeWithZone, money } from "../../display";
import { RepoMarker } from "../repos/RepoMarker";
import { AUTONOMY, autonomyOf } from "./autonomy";
import { BudgetRow, spentOf } from "./budget";
import { ChangePencil } from "./ChangePencil";
import { type ChangeStep } from "./changeLink";
import { LOCKED_SENTENCE } from "./steps/locked";
import { offers } from "./steps/sources";
import { valuesOf } from "./steps/useGoalForm";
import { useTakesByLabel } from "./noTasks";
import { spendHidden } from "./goalCost";

// The step that holds the goal's label: step 3 where the label is what the goal is made of, step 4 for a start
// that keeps it under More (steps/RunsStep.tsx).
function labelStep(goal: Goal): ChangeStep {
  const source = valuesOf(goal).source;
  return offers(source, "more") && source !== "issues" ? 4 : 3;
}

// One row's value, with the pencil that opens the Change goal page at its step, while the viewer may change the goal.
function Editable({ goalId, step, what, field, changes, children }: { goalId: string; step: ChangeStep; what: string; field?: string; changes: boolean; children: ReactNode }) {
  return (
    <Group gap="xs" wrap="nowrap" align="flex-start" justify="space-between">
      <div style={{ minWidth: 0 }}>{children}</div>
      {changes && <ChangePencil goalId={goalId} step={step} what={what} field={field} />}
    </Group>
  );
}

// About this goal: what the goal is now, read-only. Each row's pencil opens the Change goal page at its step.
export function GoalSummary({ goal, changes }: { goal: Goal; changes: boolean }) {
  const byLabel = useTakesByLabel(goal);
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
              <Editable goalId={goal.id} step={2} what="repos" changes={changes}>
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
            TIPS.repos,
          ],
          // A pull request goal takes no issues: its one pull request is what it works on.
          goal.pull_request ? [
            "Pull request",
            <Anchor href={goal.pull_request} target="_blank" rel="noreferrer" size="sm" data-testid="goal-pull-request">{goal.pull_request.replace("https://github.com/", "")}</Anchor>,
          ] : [
            "Issues from",
            <Stack gap={2}>
              <Text size="sm">
                {trackerTitle(goal.tracker ?? "github")}
                {tracker}
              </Text>
              <Text size="sm" c="dimmed">{LOCKED_SENTENCE}</Text>
              <Editable goalId={goal.id} step={labelStep(goal)} what="label" field={labelStep(goal) === 4 ? "label" : undefined} changes={changes}>
                {label}
              </Editable>
              {goal.label && !goal.watch && byLabel && (
                <Text size="sm" c="dimmed">Open issues with this label in the goal's repos join it until the goal is met.</Text>
              )}
            </Stack>,
            TIPS.issuesFrom,
          ],
          [
            "How much Muxxy does without asking",
            <Editable goalId={goal.id} step={4} what="how much Muxxy does without asking" field="autonomy" changes={changes}>
              {/* A type with a merge stage merges by its stop, so its level's words about merging would mislead. */}
              <Text size="sm">
                {goal.stages?.includes("merge") ? (
                  <>
                    {AUTONOMY[autonomyOf(goal)].label}. {goal.stop === "merge" ? "Muxxy merges the pull request once its checks and review pass, as Stop after says." : goal.stop === "comment" ? "Muxxy only posts its review: the goal stops after Review and comment." : "You merge the pull request: the goal stops after Review, comment, and fix."}
                  </>
                ) : (
                  <>
                    {AUTONOMY[autonomyOf(goal)].label}: {AUTONOMY[autonomyOf(goal)].says}
                  </>
                )}
              </Text>
            </Editable>,
            TIPS.autonomy,
          ],
          // A teammate's goal whose spend is its owner's alone (spendHidden) has no Budget row.
          ...(spendHidden(goal)
            ? []
            : ([
                [
                  "Budget",
                  <Stack gap={2}>
                    <Text size="sm">Spent {money(spentOf(goal))}</Text>
                    <BudgetRow goal={goal} readOnly={!changes} />
                  </Stack>,
                  TIPS.budget,
                ],
              ] as [string, ReactNode, string][])),
          ["Started", <Text size="sm">{goal.started_at ? dateTimeWithZone(goal.started_at) : "Not started"}</Text>],
        ]}
      />
    </Stack>
  );
}
