import { useState } from "react";
import { Group, Paper, ScrollArea, Select, SimpleGrid, Stack, Text } from "@mantine/core";
import { IconCheck, IconCopy } from "@tabler/icons-react";
import { notifications } from "@mantine/notifications";
import { api, type AttemptsCompare } from "../../api";
import { ErrorAlert } from "../../components/ui";
import { CandidateName, DecisionBadge } from "./words";
import { ActionButton } from "../../components/ActionButton";
import { CommandButton } from "../../components/CommandButton";
import { buttonLabel, described } from "../../commands";
import { useData } from "../../data";
import { money } from "../../display";
import { TASK } from "./taskCommands";

// On a task that has not started: run it as several attempts at once, for an operator to compare and pick one.
// Run attempts is the task's command (taskCommands.ts): busy until the page shows the task with its new count,
// with a failure beside it (action.ts).
export function RunAttempts({ taskId, attempts }: { taskId: string; attempts: number }) {
  const [count, setCount] = useState(String(Math.max(2, attempts)));
  return (
    <Paper withBorder p="sm" mb="md">
      <Group gap="sm" align="flex-end">
        <Select label="Attempts at once" data={["2", "3", "4"]} value={count} onChange={(v) => setCount(v ?? "2")} w={160} />
        <CommandButton
          command={TASK.set_attempts}
          given={{ task: taskId, count: Number(count) }}
          leftSection={<IconCopy size={16} />}
          variant="light"
          doing="Setting…"
          onDone={() => notifications.show({ color: "teal", title: `${count} attempts`, message: "The task runs them at the same time on its tier's models, then waits for you to pick one." })}
        />
        {attempts > 1 && <Text size="sm" c="dimmed">Set to {attempts} attempts.</Text>}
      </Group>
    </Paper>
  );
}

// Why an attempt did not finish: what happened in words, as the server names it (why), with the reason as
// recorded under it.
function WhyNot({ detail, why }: { detail: string; why?: string | null }) {
  return (
    <Stack gap={0} data-testid="attempt-why">
      {why && <Text size="xs" c="red">{why}</Text>}
      <Text size="xs" c={why ? "dimmed" : "red"}>Recorded: {detail}</Text>
    </Stack>
  );
}

function PatchView({ patch }: { patch: string }) {
  return (
    <ScrollArea.Autosize mah="45vh">
      <div style={{ fontFamily: "var(--mantine-font-family-monospace)", fontSize: 11, whiteSpace: "pre" }}>
        {patch.split("\n").map((line, i) => (
          <div
            key={i}
            style={{
              background: line.startsWith("+") && !line.startsWith("+++") ? "var(--mantine-color-teal-light)" : line.startsWith("-") && !line.startsWith("---") ? "var(--mantine-color-red-light)" : line.startsWith("@@") ? "var(--mantine-color-blue-light)" : undefined,
            }}
          >
            {line}
          </div>
        ))}
      </div>
    </ScrollArea.Autosize>
  );
}

// A task's attempts side by side: each one's candidate, how it ended, cost, files and lines changed, and its diff.
// While the task waits, Pick this one sends the operator's choice; its changes become the pull request. The store
// reads the attempts again when the task changes, and a failed read keeps them shown with the reason. picks: the
// reader may change the task (its `mine`); anyone else reads the attempts with no Pick.
export function CompareAttempts({ taskId, picks = true }: { taskId: string; picks?: boolean }) {
  const read = useData(api.attempts(taskId));
  const compare: AttemptsCompare | null = read.data;
  const [picked, setPicked] = useState<number | null>(null);

  if (!compare && read.error) return <ErrorAlert error={read.error} />;
  if (!compare) return <Text size="sm" c="dimmed">Reading the attempts…</Text>;
  if (!compare.attempts.length) return null;
  return (
    <Stack gap="sm">
      <ErrorAlert error={read.error} />
      {compare.waiting && picks && <Text size="sm">The task is waiting for you. Pick the attempt whose changes should become the pull request.</Text>}
      <SimpleGrid cols={{ base: 1, md: Math.min(compare.attempts.length, 4) }}>
        {compare.attempts.map((a) => {
          const added = a.files.reduce((s, f) => s + f.additions, 0);
          const removed = a.files.reduce((s, f) => s + f.deletions, 0);
          return (
            <Paper key={a.attempt} withBorder p="sm" data-testid={`attempt-${a.attempt}`}>
              <Stack gap={6}>
                <Group justify="space-between">
                  <Text fw={650}>Attempt {a.attempt}</Text>
                  <DecisionBadge decision={a.decision} />
                </Group>
                <CandidateName pair={a.candidate} />
                <Text size="xs" c="dimmed">
                  {money(a.spent_usd)} spent · {a.files.length} {a.files.length === 1 ? "file" : "files"} changed · {added} {added === 1 ? "line" : "lines"} added, {removed} removed
                </Text>
                {a.decision !== "finished" && a.detail && <WhyNot detail={a.detail} why={a.why} />}
                {a.patch && <PatchView patch={a.patch} />}
                {compare.waiting && picks && (a.pickable ?? a.decision === "finished") && (
                  <ActionButton
                    size="xs"
                    leftSection={<IconCheck size={14} />}
                    disabled={picked !== null}
                    doing="Picking…"
                    run={async (run) => {
                      await run(described(TASK.pick_attempt, { task: taskId, attempt: a.attempt }));
                      setPicked(a.attempt);
                      notifications.show({ color: "teal", title: `Attempt ${a.attempt} picked`, message: "Its changes become the pull request." });
                    }}
                  >
                    {picked === a.attempt ? "Picked" : buttonLabel(TASK.pick_attempt)}
                  </ActionButton>
                )}
              </Stack>
            </Paper>
          );
        })}
      </SimpleGrid>
    </Stack>
  );
}
