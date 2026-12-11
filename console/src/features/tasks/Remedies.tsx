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

// The spend limit a retry gets: the task's own, doubled when the last one was used up.
export function retryLimit(task: Pick<Task, "max_usd">, more: boolean): number {
  const limit = Number(task.max_usd ?? DEFAULT_LIMIT) || DEFAULT_LIMIT;
  return more ? limit * 2 : limit;
}

// Every task the groups can retry from here, each with the spend limit its own Retry would give it. What the
// Overview's Retry all sends: the one fix that needs no reading first. A link to Configuration or a task
// stays a link.
export function retryAllPlan(groups: { diagnosis: Diagnosis; items: { taskId?: string | null; retry?: boolean; max_usd?: string | null }[] }[]): { id: string; limit: number }[] {
  return groups.flatMap(({ diagnosis, items }) => {
    const more = diagnosis.remedies.includes("retry_more");
    if (!more && !diagnosis.remedies.includes("retry")) return [];
    return items.flatMap((i) => (i.taskId && i.retry
      ? [{ id: i.taskId, limit: retryLimit({ max_usd: i.max_usd ?? null }, more) }]
      : []));
  });
}

// Sends each task back to the queue in turn, each with its own spend limit. A send that fails stops the rest, and
// once some went its failure says how many. Each answer shows on every page at once (action.ts). onChanged: for a
// page that shows a list the store does not hold, told whether or not every retry went.
async function retryEach(run: Run, plan: { id: string; limit: number }[], onChanged?: () => void): Promise<void> {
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
export function RetryAll({ plan, onChanged }: { plan: { id: string; limit: number }[]; onChanged?: () => void }) {
  const [done, setDone] = useState(false);
  if (plan.length < 2) return null;
  const total = plan.reduce((sum, p) => sum + p.limit, 0);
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
        says={`Each task runs again with its own spend limit. Together they can spend at most ${usd(total)}.`}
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
  // The tasks the diagnosis covers, which Retry sends back to the queue.
  tasks: Pick<Task, "id" | "max_usd">[];
  // False when the tasks cannot be retried from here: the list of needs asks for no retry.
  retry?: boolean;
  issueRef?: string;
  onChanged?: () => void;
}) {
  const [sent, setSent] = useState(false);
  const more = diagnosis.remedies.includes("retry_more");
  const retries = mayRetry && (more || diagnosis.remedies.includes("retry")) && tasks.length > 0;
  const url = issueRef ? issueUrl(issueRef) : null;

  const retry = async (run: Run) => {
    await retryEach(run, tasks.map((task) => ({ id: task.id, limit: retryLimit(task, more) })), onChanged);
    setSent(true);
  };

  const label = tasks.length > 1 ? `Retry all ${tasks.length}` : more ? `Retry with $${retryLimit(tasks[0] ?? {}, true).toFixed(2)}` : "Retry";
  const raisesManyLimits = more && tasks.length > 1;
  const total = raisesManyLimits ? tasks.reduce((sum, task) => sum + retryLimit(task, true), 0) : 0;
  const config = CONFIG_TAB[diagnosis.kind] ?? ["ai_models", "AI models"];
  return (
    <Group gap="sm" onClick={(e) => e.stopPropagation()}>
      {retries && raisesManyLimits && (
        <ConfirmButton
          size="compact-sm"
          variant="filled"
          disabled={sent}
          leftSection={<IconArrowBackUp size={14} />}
          label={sent ? "Sent back to the queue" : label}
          title="Retry with higher spend limits?"
          says={`Retry ${tasks.length} tasks with spend limits that add up to ${usd(total)}, double what they had.`}
          confirm={label}
          onConfirm={retry}
        />
      )}
      {retries && !raisesManyLimits && (
        <ActionButton size="compact-sm" variant="filled" disabled={sent} leftSection={<IconArrowBackUp size={14} />} doing="Retrying…" run={retry}>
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
      {retries && tasks.length === 1 && !sent && <Text size="xs" c="dimmed">Each retry can spend up to {usd(retryLimit(tasks[0], more))}.</Text>}
    </Group>
  );
}
