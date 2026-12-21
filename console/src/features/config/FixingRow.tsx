import { Anchor, Button, Group, Text } from "@mantine/core";
import { Link } from "react-router-dom";
import { statusLabel } from "../../components/status";
import { useData } from "../../data";
import { money } from "../../display";
import { adminApi } from "../admin/api";
import { AUTONOMY } from "../goals/autonomy";
import { SELF_HEALING_START } from "../goals/steps/sources";

// The System health tab's Fixing row: the open goal that watches System health's label, with its status, level,
// issues in progress and spend this month against its budget; or, with none, a button that opens New goal with the
// Self-healing system card picked.
export function FixingRow() {
  const read = useData(adminApi.selfHealing());
  const shown = read.data;
  if (!shown) {
    return <Text size="sm" c="dimmed">{read.error ? "Not known: Muxxy could not read the goal that fixes these issues." : "Loading…"}</Text>;
  }
  const goal = shown.goal;
  if (!goal) {
    return (
      <Group gap="sm" data-testid="fixing-none">
        <Text size="sm">No goal fixes these issues yet. Muxxy files them, and they wait for a person.</Text>
        <Button component={Link} to={SELF_HEALING_START} size="xs" variant="default">Start the self-healing goal</Button>
      </Group>
    );
  }
  const progress = goal.in_progress === null ? null : `${goal.in_progress} ${goal.in_progress === 1 ? "issue" : "issues"} in progress`;
  const spend = goal.max_usd ? `${money(goal.spent_usd ?? 0)} of ${money(goal.max_usd)} this month` : null;
  const facts = [statusLabel(goal.status), AUTONOMY[goal.autonomy].label, progress, spend].filter(Boolean).join(" · ");
  return (
    <Text size="sm" data-testid="fixing-goal">
      <Anchor component={Link} to={`/goals/${goal.id}`} size="sm">{goal.title}</Anchor> watches the label and fixes each issue.{" "}
      <Text span size="sm" c="dimmed">{facts}</Text>
    </Text>
  );
}
