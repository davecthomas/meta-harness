import { blockedWait, waitedOn } from "./waitWords";
import { HoldLine } from "./HoldLine";
import { Group, Text } from "@mantine/core";
import { IconHourglass, IconLock } from "@tabler/icons-react";
import type { Task } from "../../api";
import { joined, HolderLine } from "./HolderLine";
import { Anchor } from "@mantine/core";
import { Link } from "react-router-dom";
import { api, refLabel } from "../../api";
import { TaskName } from "../../components/TaskName";
import { IssueLink } from "../../components/ui";
import { useData } from "../../data";

// Why a queued or blocked task waits, in one line, wherever a task is listed: a card on a goal's board, a
// row of the task table. Waiting so two tasks never change the same files at once is a reason to wait, and
// says which tasks it waits for. Nothing for a task that does not wait. Any other reason is cut at three lines, so
// a long one keeps a card or a row short; the button to the reason as written stays after the cut words.
export function drawsWaitLine(task: Pick<Task, "status" | "held">): boolean {
  return task.status === "blocked" || (task.status === "queued" && !!task.held);
}

// A blocked task's wait, naming each issue. An issue with a task in Muxxy is that task's name, linked to its page,
// as the file wait names its tasks. One with no task yet is its issue name, linked to the goal that shows it.
function BlockedLine({ task }: { task: Pick<Task, "goal_id" | "depends_on" | "waits_on"> }) {
  const found = useData(task.goal_id ? api.goalIssuesChecked(task.goal_id) : null).data;
  const refs = waitedOn(task);
  if (!refs.length) return <Text size="xs" c="dimmed">{blockedWait(task)}</Text>;
  const names = new Map(refs.map((ref) => [ref, refLabel(ref)]));
  const taskOf = (ref: string) => found?.issues.find((i) => i.ref === ref)?.task_id;
  return (
    <Text size="xs" c="dimmed" component="div" onClick={(e) => e.stopPropagation()}>
      Waiting for{" "}
      {joined(
        refs.map((ref) => {
          const id = taskOf(ref);
          if (id) return <TaskName key={ref} id={id} size="xs" />;
          return task.goal_id ? (
            <Anchor key={ref} component={Link} to={`/goals/${task.goal_id}`} size="xs">{names.get(ref)}</Anchor>
          ) : (
            <IssueLink key={ref} issueRef={ref} />
          );
        }),
      )}{" "}
      to finish
    </Text>
  );
}

export function WaitLine({ task }: { task: Pick<Task, "status" | "held" | "goal_id" | "depends_on" | "waits_on"> }) {
  if (task.status === "blocked") {
    return (
      <Group gap={4} wrap="nowrap" data-testid="wait-line">
        <IconLock size={12} color="var(--mantine-color-yellow-6)" style={{ flex: "none" }} />
        <BlockedLine task={task} />
      </Group>
    );
  }
  if (task.status !== "queued" || !task.held) return null;
  const holders = task.held.kind === "repo_area" ? ((task.held.detail?.holders as string[] | undefined) ?? []) : [];
  return (
    // It only keeps a click on its words from opening the row around it, so it is no control: its links are.
    <Group gap={4} wrap="wrap" data-testid="wait-line" role="presentation" onClick={(e) => e.stopPropagation()}>
      <IconHourglass size={12} color="var(--mantine-color-gray-6)" style={{ flex: "none" }} />
      {holders.length ? (
        <HolderLine held={task.held} goalId={task.goal_id} />
      ) : (
        <Text size="xs" c="dimmed"><HoldLine held={task.held} lines={3} /></Text>
      )}
    </Group>
  );
}
