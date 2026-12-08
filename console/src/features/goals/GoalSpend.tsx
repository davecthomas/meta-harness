import { useEffect } from "react";
import { Anchor, Center, Group, Loader, Progress, Stack, Table, Text } from "@mantine/core";
import { Link } from "react-router-dom";
import { api, type GoalSpend as Spent } from "../../api";
import { changed, useData } from "../../data";
import { DataTable, ErrorAlert, StatusBadge } from "../../components/ui";
import { GOAL_CHANGED } from "./goalSync";

const KINDS: [string, string][] = [["task", "Tasks' own runs"], ["review", "Reviews"], ["fix", "Fixes"]];

// Where a goal's money went, shown in its Spend tab: how much went to the tasks' own runs, to reviews and
// to fixes, and each task with what its runs spent, the most expensive first. It reads when the tab opens and
// again when the goal changes.
export function GoalSpend({ goalId }: { goalId: string }) {
  const key = `goal-spend:${goalId}`;
  const { data: spend, error } = useData(key, () => api.goalSpend(goalId));
  useEffect(() => {
    const again = (event: Event) => {
      if ((event as CustomEvent<string>).detail === goalId) void changed(key);
    };
    window.addEventListener(GOAL_CHANGED, again);
    return () => window.removeEventListener(GOAL_CHANGED, again);
  }, [goalId, key]);
  const tasks = spend?.tasks ?? [];
  const total = spend ? Number(spend.usd) : 0;
  const sum = (pick: (task: Spent["tasks"][number]) => number) => tasks.reduce((all, task) => all + pick(task), 0);
  return (
    <Stack gap="md" data-testid="goal-spend">
      <ErrorAlert error={error} />
      {!spend && !error && <Center h={120}><Loader /></Center>}
      {spend && (
        <>
          <Text size="sm">
            <Text span fw={650}>${total.toFixed(2)}</Text> spent{spend.max_usd ? ` of a $${Number(spend.max_usd).toFixed(2)} budget` : ""}, across {tasks.length} tasks.
          </Text>
          <Group gap="xl" data-testid="goal-spend-kinds">
            {KINDS.map(([kind, name]) => {
              const usd = Number((spend.by_kind ?? {})[kind] ?? 0);
              return (
                <Stack key={kind} gap={2} w={180}>
                  <Text size="xs" c="dimmed">{name}: ${usd.toFixed(2)}{total ? ` (${Math.round((100 * usd) / total)}%)` : ""}</Text>
                  <Progress aria-label={`${name} share of spend`} value={total ? (100 * usd) / total : 0} color={kind === "review" ? "grape" : kind === "fix" ? "orange" : "blue"} />
                </Stack>
              );
            })}
          </Group>
          <DataTable head={["Task", "Status", "Runs", "Turns", "Own runs", "Reviews", "Fixes", "Total"]} minWidth={760}>
            {tasks.map((task) => (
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
              <Table.Td><Text size="sm" fw={650}>Total, {tasks.length} tasks</Text></Table.Td>
              <Table.Td />
              <Table.Td><Text size="sm" fw={650}>{sum((t) => t.runs)}</Text></Table.Td>
              <Table.Td><Text size="sm" fw={650}>{sum((t) => t.turns)}</Text></Table.Td>
              {(["task", "review", "fix"] as const).map((kind) => (
                <Table.Td key={kind}><Text size="sm" fw={650}>${Number((spend.by_kind ?? {})[kind] ?? 0).toFixed(2)}</Text></Table.Td>
              ))}
              <Table.Td><Text size="sm" fw={650}>${total.toFixed(2)}</Text></Table.Td>
            </Table.Tr>
          </DataTable>
        </>
      )}
    </Stack>
  );
}
