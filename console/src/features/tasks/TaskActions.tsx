import { useEffect, useState } from "react";
import { Button, Group, Modal, NumberInput, Stack, Text, Tooltip } from "@mantine/core";
import { IconArrowBackUp, IconCheck, IconGitMerge, IconX } from "@tabler/icons-react";
import { api, type Task } from "../../api";
import { ConfirmButton } from "../../components/ConfirmButton";
import { heldBy } from "../../components/Outside";
import { offeredMoves } from "./TaskManagerPanel";

// The supervisor's moves (supervisor/moves.py) each button here stands for. A button shows when the task's
// standing offers one of its moves to a person; a task Muxxy or an outside system has is offered none.
const MERGES = ["merge", "resolve_and_merge", "merge_as_is"];
const RETRIES = ["retry", "retry_stronger"];
const WAITING = ["ready", "review_unresolved"];

// What each action does, said on the button's tooltip and in its dialog, so none has to be guessed.
export function describe(action: "retry" | "merge" | "cancel" | "done", task: Task): string {
  if (action === "retry")
    return task.pr_url
      ? "Sends the task back to the queue. Its pull request goes through checks, review and fixes again. Its fix rounds and its spend start again from zero. If the pull request has merged, the task closes."
      : "Sends the task back to the queue to run from the start. Its spend starts again from zero.";
  if (action === "merge")
    return "Merges the pull request through the merge queue, even if the goal's auto-merge is off. The task then waits for the checks on the merge commit.";
  if (action === "done") return "Marks the task closed, because its pull request merged. Nothing changes on GitHub.";
  return "Marks the task canceled. Its pull request stays open on GitHub; close it there if you don't want it.";
}

// What the server serves with a failed task: whether the Task Manager is about to retry it (`coming`), the line to
// show, when that claim ends (`until`) and the reason for a retry that did not happen. The browser never works
// this out from the task's fields.
type RetryRule = { coming: boolean; says: string; until: string | null; reason: string };
const NOT_RETRIED = "The Task Manager did not retry this task within 2 minutes, so it is yours.";

// Whether the served retry rule still applies, and when the claim ends it, the clock being the browser's only part.
function useRetryRule(task: Task): { says: string; reason: string } {
  const rule = (task as Task & { retry?: RetryRule | null }).retry;
  const until = rule?.coming && rule.until ? Date.parse(rule.until) : NaN;
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!Number.isFinite(until)) return;
    const wait = until - Date.now();
    if (wait <= 0) return setNow(Date.now());
    const timer = setTimeout(() => setNow(Date.now()), wait);
    return () => clearTimeout(timer);
  }, [until]);
  if (!rule) return { says: "", reason: "" };
  if (rule.coming && !(Number.isFinite(until) && now >= until)) return { says: rule.says, reason: "" };
  if (rule.coming) return { says: "", reason: rule.reason || NOT_RETRIED };
  return { says: "", reason: rule.reason };
}

// The actions an ended task offers: Retry, Merge, and Mark done or Cancel, each saying what it does. A task
// still working offers none of these; the page's Cancel task stops it.
export function TaskActions({ task, status, merged, onChanged, onError }: {
  task: Task;
  status: string;
  // Whether the task's pull request merged, as its events record.
  merged: boolean;
  onChanged: (task: Task) => void;
  onError: (message: string) => void;
}) {
  const [retrying, setRetrying] = useState(false);
  const [limit, setLimit] = useState<number | string>(Number(task.max_usd ?? 10) || 10);
  const [busy, setBusy] = useState(false);

  async function run(action: () => Promise<Task>) {
    setBusy(true);
    try {
      onChanged(await action());
      setRetrying(false);
    } catch (err) {
      onError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  const { says, reason } = useRetryRule(task);
  const offered = offeredMoves(task);
  const held = !!heldBy(task);
  const canMerge = offered.some((move) => MERGES.includes(move)) && !merged;
  // A canceled task may be run again by whoever canceled it. The supervisor ranks no move for one, so this
  // one button still goes by the status.
  const canRetry = offered.some((move) => RETRIES.includes(move)) || (!held && status === "canceled" && task.task_type !== "plan");
  return (
    <>
      {says && status === "failed" && <Text size="sm" c="dimmed">{says}</Text>}
      {reason && status === "failed" && <Text size="sm" c="dimmed">{reason}</Text>}
      {canRetry && !(says && status === "failed") && (

        <Tooltip label={describe("retry", task)} multiline w={320}>
          <Button variant="light" leftSection={<IconArrowBackUp size={16} />} onClick={() => setRetrying(true)}>Retry</Button>
        </Tooltip>
      )}
      {canMerge && (
        <ConfirmButton
          label="Merge"
          title="Merge this pull request?"
          says={`${describe("merge", task)} A merge to the repository's default branch cannot be undone from here.`}
          color="teal"
          variant="light"
          leftSection={<IconGitMerge size={16} />}
          onConfirm={async () => onChanged(await api.mergeTask(task.id))}
        />
      )}
      {!held && WAITING.includes(status) && (
        <ConfirmButton
          label={merged ? "Mark done" : "Cancel task"}
          title={merged ? "Mark this task done?" : "Cancel this task?"}
          says={describe(merged ? "done" : "cancel", task)}
          cancel={merged ? undefined : "Keep the task"}
          color={merged ? undefined : "red"}
          variant="light"
          leftSection={merged ? <IconCheck size={16} /> : <IconX size={16} />}
          onConfirm={async () => onChanged(await api.clearTask(task.id))}
        />
      )}
      <Modal opened={retrying} onClose={() => setRetrying(false)} title="Retry the task">
        <Stack gap="md">
          <Text size="sm">{describe("retry", task)}</Text>
          <NumberInput
            label="Spend limit"
            description="For all the runs of this retry."
            prefix="$"
            min={0.1}
            decimalScale={2}
            value={limit}
            onChange={setLimit}
          />
          <Group justify="flex-end">
            <Button variant="default" onClick={() => setRetrying(false)}>Not now</Button>
            <Button loading={busy} disabled={!(Number(limit) > 0)} onClick={() => void run(() => api.retryTask(task.id, Number(limit)))}>Retry</Button>
          </Group>
        </Stack>
      </Modal>
    </>
  );
}
