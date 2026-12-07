import { errorText } from "../../components/ReadFailed";
import { useEffect, useState } from "react";
import { Anchor, Center, Group, Loader, Modal, Progress, Stack, Table, Text } from "@mantine/core";
import { Link } from "react-router-dom";
import { api, type GoalSpend as Spent } from "../../api";
import { DataTable, ErrorAlert, StatusBadge } from "../../components/ui";

const KINDS: [string, string][] = [["task", "Tasks' own runs"], ["review", "Reviews"], ["fix", "Fixes"]];

// Where a goal's money went, opened from its spend line: how much went to the tasks' own runs, to reviews and
// to fixes, and each task with what its runs spent, the most expensive first.
// goalName: the goal's name, shown under the title as a link to the goal, since the window can outlive the
// page it was opened from in the reader's attention.
export function GoalSpend({ goalId, goalName, opened, onClose }: { goalId: string; goalName?: string; opened: boolean; onClose: () => void }) {
  const [spend, setSpend] = useState<Spent | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!opened) return;
    setSpend(null);
    api.goalSpend(goalId).then(setSpend, (err) => setError(errorText(err)));
  }, [goalId, opened]);
  const total = spend ? Number(spend.usd) : 0;
  const sum = (pick: (task: Spent["tasks"][number]) => number) => (spend?.tasks ?? []).reduce((all, task) => all + pick(task), 0);
  return (
    <Modal
      opened={opened}
      onClose={onClose}
      size="xl"
      title={
        <Stack gap={2}>
          <span>Where the goal's money went</span>
          <Anchor component={Link} to={`/goals/${goalId}`} size="sm" fw={400} onClick={onClose} data-testid="goal-spend-goal">
            {goalName ?? goalId}
          </Anchor>
        </Stack>
      }
    >
      <ErrorAlert error={error} />
      {!spend && !error && <Center h={120}><Loader /></Center>}
      {spend && (
        <Stack gap="md">
          <Text size="sm">
            <Text span fw={650}>${total.toFixed(2)}</Text> spent{spend.max_usd ? ` of a $${Number(spend.max_usd).toFixed(2)} budget` : ""}, across {spend.tasks.length} tasks.
          </Text>
          <Group gap="xl" data-testid="goal-spend-kinds">
            {KINDS.map(([kind, name]) => {
              const usd = Number(spend.by_kind[kind] ?? 0);
              return (
                <Stack key={kind} gap={2} w={180}>
                  <Text size="xs" c="dimmed">{name}: ${usd.toFixed(2)}{total ? ` (${Math.round((100 * usd) / total)}%)` : ""}</Text>
                  <Progress aria-label={`${name} share of spend`} value={total ? (100 * usd) / total : 0} color={kind === "review" ? "grape" : kind === "fix" ? "orange" : "blue"} />
                </Stack>
              );
            })}
          </Group>
          <DataTable head={["Task", "Status", "Runs", "Turns", "Own runs", "Reviews", "Fixes", "Total"]} minWidth={760}>
            {spend.tasks.map((task) => (
              <Table.Tr key={task.task_id} data-testid={`goal-spend-${task.task_id}`}>
                <Table.Td><Anchor component={Link} to={`/tasks/${task.task_id}?tab=spend`} size="sm">{task.title ?? task.task_id}</Anchor></Table.Td>
                <Table.Td><StatusBadge status={task.shown ?? task.status} /></Table.Td>
                <Table.Td><Text size="sm">{task.runs}</Text></Table.Td>
                <Table.Td><Text size="sm">{task.turns}</Text></Table.Td>
                {(["task", "review", "fix"] as const).map((kind) => (
                  <Table.Td key={kind}><Text size="sm">${Number(task.by_kind[kind] ?? 0).toFixed(2)}</Text></Table.Td>
                ))}
                <Table.Td><Text size="sm" fw={650}>${Number(task.usd).toFixed(2)}</Text></Table.Td>
              </Table.Tr>
            ))}
            <Table.Tr data-testid="goal-spend-total" style={{ borderTop: "2px solid var(--mantine-color-default-border)" }}>
              <Table.Td><Text size="sm" fw={650}>Total, {spend.tasks.length} tasks</Text></Table.Td>
              <Table.Td />
              <Table.Td><Text size="sm" fw={650}>{sum((t) => t.runs)}</Text></Table.Td>
              <Table.Td><Text size="sm" fw={650}>{sum((t) => t.turns)}</Text></Table.Td>
              {(["task", "review", "fix"] as const).map((kind) => (
                <Table.Td key={kind}><Text size="sm" fw={650}>${Number(spend.by_kind[kind] ?? 0).toFixed(2)}</Text></Table.Td>
              ))}
              <Table.Td><Text size="sm" fw={650}>${total.toFixed(2)}</Text></Table.Td>
            </Table.Tr>
          </DataTable>
        </Stack>
      )}
    </Modal>
  );
}
