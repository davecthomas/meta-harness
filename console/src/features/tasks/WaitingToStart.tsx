import type { ReactElement } from "react";
import { blockedWait } from "./waitWords";
import { HoldLine } from "./HoldLine";
import { HolderLine } from "./HolderLine";
import { Said } from "../../components/Said";
import { Anchor, Group, Stack, Text } from "@mantine/core";
import { IconHourglass } from "@tabler/icons-react";
import { Link } from "react-router-dom";
import { api, type IssueProgress, type Task } from "../../api";
import { IssueLink, StatusBadge } from "../../components/ui";
import { RaiseGoalBudget } from "../goals/budget";
import { TaskName } from "../../components/TaskName";
import { readNow, useData } from "../../data";
import { dateTimeWithZone } from "../../display";
import { Notice } from "../../components/Notice";

// A task that has not started says why at the top of its page in a sentence, and what would start it: the action
// when it is the operator's to take, or that nothing is needed. A blocked task shows each issue it waits on.

// The tasks a hold waits on, each by its name: a name says which task, an ID does not.
const TaskLinks = ({ ids }: { ids: string[] }) => (
  <Stack gap={2}>
    {ids.map((id) => <TaskName key={id} id={id} />)}
  </Stack>
);

// In a list or on a card: why a queued or blocked task waits, in a line. Null for a task that does not wait.
export function waitReason(task: Pick<Task, "status" | "held" | "depends_on" | "waits_on" | "starts">): string | null {
  if (task.status === "blocked") {
    return blockedWait(task);
  }
  if (task.status !== "queued") return null;
  return task.held ? (task.held.said?.short ?? "waiting") : (task.starts?.short ?? "waiting to start");
}

function Blocked({ task }: { task: Task }) {
  // Where each issue of the goal stands, read again when one of them changes.
  const found = useData(task.goal_id ? api.goalIssuesChecked(task.goal_id) : null).data;
  const issues: Record<string, IssueProgress> = found ? Object.fromEntries(found.issues.map((i) => [i.ref, i])) : {};
  const refs = task.depends_on ?? [];
  // A task whose goal ended is the Task Manager's to cancel: its panel says so. Here, each issue it waits for.
  return (
    <Stack gap={6}>
      {/* Why it waits is beside its badge; here, where each issue it waits for stands. */}
      {refs.map((ref) => {
        const issue = issues[ref];
        return (
          <Group key={ref} gap="xs" data-testid={`waits-on-${ref}`}>
            <IssueLink issueRef={ref} />
            {issue && <Text size="sm">{issue.state}</Text>}
            {issue?.task_id && (
              <>
                <StatusBadge status={issue.shown ?? issue.task_status ?? "queued"} />
                <Anchor component={Link} to={`/tasks/${issue.task_id}`} size="sm">Open its task</Anchor>
              </>
            )}
          </Group>
        );
      })}
    </Stack>
  );
}

// What lifts a hold that is a person's (held.move, served by the scheduler). Null for a hold that ends by itself.
function moveOf(task: Task): ReactElement | null {
  const held = task.held;
  const goalId = (held?.detail?.goal_id as string | undefined) ?? task.goal_id;
  if (!goalId) return null;
  // Once the goal's budget is raised, the task is read again through the store, and every part showing it shows it.
  if (held?.move === "raise_goal_budget") return <RaiseGoalBudget goalId={goalId} onResumed={() => void readNow(api.task(task.id))} />;
  if (held?.move === "open_goal") return <Anchor component={Link} to={`/goals/${goalId}`} size="sm">Open the goal</Anchor>;
  return null;
}

// Who holds the place a held task waits for, named: words, not a decision.
function Holders({ task }: { task: Task }) {
  const held = task.held!;
  const holders = (held.detail?.holders as string[] | undefined) ?? [];
  if (!holders.length) return null;
  if (held.kind === "repo_area") {
    return (
      <Stack gap={2}>
        <HolderLine held={held} goalId={task.goal_id} />
        {task.waits_on?.length === 0 && <Text size="xs" c="dimmed">The issues it depends on are done.</Text>}
      </Stack>
    );
  }
  return (
    <Group gap="xs" align="flex-start">
      <Text size="sm">Waiting for:</Text>
      <TaskLinks ids={holders} />
    </Group>
  );
}

export function WaitingToStart({ task }: { task: Task }) {
  if (task.status !== "queued" && task.status !== "blocked") return null;
  // A task with a pull request has run before: it waits to carry on, not to start.
  const title = task.pr_url ? "Waiting its turn" : "Waiting to start";
  const move = task.status === "queued" ? moveOf(task) : null;
  return (
    <Notice tone="info" title={title} icon={<IconHourglass size={18} />} mb="md" data-testid="waiting-to-start" action={move ?? { none: "ends" }}>
      {task.status === "blocked" ? (
        <Blocked task={task} />
      ) : task.held ? (
        <Stack gap="xs" align="flex-start">
          <Text size="sm" component="div"><HoldLine held={task.held} inline={false} /></Text>
          {!move && <Holders task={task} />}
          <Text size="sm" c="dimmed">{task.held?.yours ? "" : "Nothing for you to do. "}Waiting since {dateTimeWithZone(task.held!.since)}.</Text>
        </Stack>
      ) : (
        <Text size="sm"><Said served={task.starts} inline /></Text>
      )}
    </Notice>
  );
}
