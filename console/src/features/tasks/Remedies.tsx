import { useState } from "react";
import { Link } from "react-router-dom";
import { Anchor, Group, Text } from "@mantine/core";
import { IconArrowBackUp } from "@tabler/icons-react";
import { api, issueUrl, trackerTitle, type Diagnosis, type Task } from "../../api";
import { ApiError } from "../../client";
import { errorText } from "../../components/ReadFailed";
import { ConfirmButton } from "../../components/ConfirmButton";
import { ActionButton } from "../../components/ActionButton";
import type { Run } from "../../action";
import { usd } from "../../money";

// The actions a diagnosis offers where its message covers tasks that failed the same way: Retry for all of
// them, and links to the task, the issue and Configuration. Which apply is the server's (the diagnosis's
// remedies, supervisor/explain.py). One task's own buttons are its standing's moves (TaskMoves).

const DEFAULT_LIMIT = 10;

// Which Configuration tab holds what a failure's fix changes, and the tab's name: a link goes to the setting,
// not to the first tab.
const CONFIG_TAB: Record<string, [string, string]> = {
  grant_refused: ["ai_models", "AI models"],
  config: ["profiles", "Harness profiles"],
  limit: ["profiles", "Harness profiles"],
  refused_no_checks: ["repos", "Repositories"],
};

// The spend limit a retry sends, from the task's row: its own limit, doubled when the last one was used up, or
// DEFAULT_LIMIT for a task with no limit of its own. With no row (the page has not read the task) there is no
// number: a plain retry then sends none, so the task keeps the limit the server holds, and a retry that doubles the
// limit waits for the read. The default never stands in for a read that has not landed (first principle 9).
export function retryLimit(task: Pick<Task, "max_usd">, more: boolean): number;
export function retryLimit(task: Pick<Task, "max_usd"> | null | undefined, more: boolean): number | undefined;
export function retryLimit(task: Pick<Task, "max_usd"> | null | undefined, more: boolean): number | undefined {
  if (!task) return undefined;
  const limit = Number(task.max_usd ?? DEFAULT_LIMIT) || DEFAULT_LIMIT;
  return more ? limit * 2 : limit;
}

// A task a retry from here covers: its id, and its row once the page has read it.
export type Retryable = { id: string; task?: Pick<Task, "max_usd"> | null };

// One task's retry: its id and the spend limit it sends. No limit: the task keeps its own.
export type Retry = { id: string; limit?: number };

// Every task the groups can retry from here, each with the spend limit its own Retry would send. What the
// Overview's Retry all sends: the one fix that needs no reading first. A task whose limit doubles is left out
// until the page has read it, and its group's own Retry waits for that read. A link to Configuration or a task
// stays a link.
export function retryAllPlan(groups: { diagnosis: Diagnosis; items: { taskId?: string | null; retry?: boolean; task?: Pick<Task, "max_usd"> | null }[] }[]): Retry[] {
  return groups.flatMap(({ diagnosis, items }) => {
    const more = diagnosis.remedies.includes("retry_more");
    if (!more && !diagnosis.remedies.includes("retry")) return [];
    return items.flatMap((i) => (i.taskId && i.retry && (i.task || !more)
      ? [{ id: i.taskId, limit: retryLimit(i.task, more) }]
      : []));
  });
}

// Sends each task back to the queue in turn, each with its own spend limit. A send that fails stops the rest, and
// once some went its failure says how many. Each answer shows on every page at once (action.ts). onChanged: for a
// page that shows a list the store does not hold, told whether or not every retry went.
async function retryEach(run: Run, plan: Retry[], onChanged?: () => void): Promise<void> {
  let retried = 0;
  try {
    for (const p of plan) {
      await run(api.retryTask(p.id, p.limit));
      retried += 1;
    }
  } catch (err) {
    // The error itself goes on, so its next step is said as for any failed send (action.ts).
    if (retried && err instanceof ApiError) err.detail = `Muxxy retried ${retried} of ${plan.length} tasks, then stopped: ${errorText(err)}`;
    throw err;
  } finally {
    onChanged?.();
  }
}

// One button for every retry the groups offer, with a dialog that says how many tasks and the most they can spend.
// A retry that keeps its task's own limit has no number here, so the total is said only when every limit is known.
export function RetryAll({ plan, onChanged }: { plan: Retry[]; onChanged?: () => void }) {
  const [done, setDone] = useState(false);
  if (plan.length < 2) return null;
  const known = plan.every((p) => p.limit !== undefined);
  const total = plan.reduce((sum, p) => sum + (p.limit ?? 0), 0);
  const label = `Retry all ${plan.length} tasks`;
  return (
    <Group gap="sm">
      <ConfirmButton
        size="compact-sm"
        variant="filled"
        disabled={done}
        leftSection={<IconArrowBackUp size={14} />}
        label={done ? "Sent back to the queue" : label}
        title={`${label}?`}
        says={`Each task runs again with its own spend limit.${known ? ` Together they can spend at most ${usd(total)}.` : ""}`}
        confirm={label}
        onConfirm={async (run) => {
          await retryEach(run, plan, onChanged);
          setDone(true);
        }}
      />
    </Group>
  );
}

export function Remedies({ diagnosis, tasks, retry: mayRetry = true, issueRef, onChanged }: {
  diagnosis: Diagnosis;
  // The tasks the diagnosis covers, which Retry sends back to the queue, each with its row once the page has read it.
  tasks: Retryable[];
  // False when the tasks cannot be retried from here: the list of needs asks for no retry.
  retry?: boolean;
  issueRef?: string;
  onChanged?: () => void;
}) {
  const [sent, setSent] = useState(false);
  const more = diagnosis.remedies.includes("retry_more");
  const retries = mayRetry && (more || diagnosis.remedies.includes("retry")) && tasks.length > 0;
  const url = issueRef ? issueUrl(issueRef) : null;
  const plan: Retry[] = tasks.map((t) => ({ id: t.id, limit: retryLimit(t.task, more) }));
  // A retry that doubles the limit needs every task's row, so its button waits until the page has read them.
  const waits = more && tasks.some((t) => !t.task);

  const retry = async (run: Run) => {
    await retryEach(run, plan, onChanged);
    setSent(true);
  };

  const one = plan[0]?.limit;
  const label = tasks.length > 1 ? `Retry all ${tasks.length}` : more ? (one === undefined ? "Retry with double the limit" : `Retry with $${one.toFixed(2)}`) : "Retry";
  const raisesManyLimits = more && tasks.length > 1;
  const total = raisesManyLimits ? plan.reduce((sum, p) => sum + (p.limit ?? 0), 0) : 0;
  const config = CONFIG_TAB[diagnosis.kind] ?? ["ai_models", "AI models"];
  return (
    // It only keeps a click on its buttons and their dialogs from reaching a row or card around it: it is no control.
    <Group gap="sm" role="presentation" onClick={(e) => e.stopPropagation()}>
      {retries && raisesManyLimits && (
        <ConfirmButton
          size="compact-sm"
          variant="filled"
          disabled={sent || waits}
          leftSection={<IconArrowBackUp size={14} />}
          label={sent ? "Sent back to the queue" : label}
          title="Retry with higher spend limits?"
          says={`Retry ${tasks.length} tasks with spend limits that add up to ${usd(total)}, double what they had.`}
          confirm={label}
          onConfirm={retry}
        />
      )}
      {retries && !raisesManyLimits && (
        <ActionButton size="compact-sm" variant="filled" disabled={sent || waits} leftSection={<IconArrowBackUp size={14} />} doing="Retrying…" run={retry}>
          {sent ? "Sent back to the queue" : label}
        </ActionButton>
      )}
      {diagnosis.remedies.includes("config") && (
        <Anchor component={Link} to={`/config?kind=${config[0]}`} size="sm">Configuration, {config[1]}</Anchor>
      )}
      {diagnosis.remedies.includes("task") && tasks.length === 1 && (
        <Anchor component={Link} to={`/tasks/${tasks[0].id}`} size="sm">Open the task</Anchor>
      )}
      {diagnosis.remedies.includes("issue") && url && (
        <Anchor href={url} target="_blank" size="sm">Edit the issue in {trackerTitle(issueRef ? issueRef.split(":")[0] : "github")}</Anchor>
      )}
      {retries && tasks.length === 1 && !sent && one !== undefined && <Text size="xs" c="dimmed">Each retry can spend up to {usd(one)}.</Text>}
      {retries && waits && !sent && <Text size="xs" c="dimmed">{tasks.length > 1 ? "Retry waits for the tasks' spend limits to load." : "Retry waits for the task's spend limit to load."}</Text>}
    </Group>
  );
}
