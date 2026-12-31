import { Card, Group, Stack, Text } from "@mantine/core";
import type { Goal } from "../../api";
import { Said } from "../../components/Said";
import { dateTimeWithZone } from "../../display";
import { HealthStatus } from "../admin/HealthStatus";

// Where the problem stands, in words (docs/technical-design.md, State).
const STATE: Record<string, string> = {
  seen: "seen",
  suggested: "suggested for a fix",
  filed: "filed as an issue",
  fixing: "being fixed",
  fix_merged: "fixed, and waiting for its deploy",
  verified: "verified as fixed",
  regressed: "back after its fix",
  dismissed: "dismissed",
};

// A sysadmin goal's page shows the problem it fixes above the board, so its reason is in view: what was logged,
// by which service, how often this week and when last, its priority and where it stands.
export function HealthProblem({ goal }: { goal: Pick<Goal, "health_problem"> }) {
  const problem = goal.health_problem;
  if (!problem) return null;
  const times = problem.week_count === 1 ? "once" : `${problem.week_count} times`;
  return (
    <Card withBorder padding="md" mb="md" data-testid="goal-health-problem">
      <Stack gap={6}>
        <Group gap="md" wrap="wrap">
          <Text size="sm" fw={600}>The problem this goal fixes</Text>
          <HealthStatus problem={problem} kind={problem.kind} />
        </Group>
        {problem.freshness_reason && <Text size="sm">{problem.freshness_reason}</Text>}
        <Said raw={problem.message} />
        <Text size="sm" c="dimmed">
          {`The ${problem.service} logged it ${times} this week, last on ${dateTimeWithZone(problem.last_seen)}.`}
          {!problem.freshness && ` It is ${STATE[problem.state] ?? problem.state}.`}
        </Text>
      </Stack>
    </Card>
  );
}
