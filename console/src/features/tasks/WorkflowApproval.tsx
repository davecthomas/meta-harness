import { errorText } from "../../components/ReadFailed";
import { useEffect, useState } from "react";
import { Alert, Button, Code, Group, ScrollArea, Stack, Text } from "@mantine/core";
import { IconShieldCheck } from "@tabler/icons-react";
import { api, type Task } from "../../api";
import { ConfirmButton } from "../../components/ConfirmButton";
import type { WorkflowChange } from "./api";
import { offers } from "./TaskManagerPanel";
import { notMoved } from "../../client";
import { notMovedSend } from "../../action";

// At the top of the page of a task whose push changes a workflow file: the whole change, with the buttons that
// push it or end the task. Nothing is approved that is not on the page: the approval names the change by its
// digest, and the service refuses one for a change made since. Without the change there is no approve button.
export function WorkflowApproval({ task, onChanged }: { task: Task; onChanged: (task: Task) => void }) {
  // Shown while the served moves offer the approval (moves.served): the task waits on it.
  const waits = offers(task, "approve_workflow_change");
  const [change, setChange] = useState<WorkflowChange | null>(null);
  const [busy, setBusy] = useState(false);
  const [approved, setApproved] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [reads, setReads] = useState(0);
  useEffect(() => {
    if (!waits) return;
    let live = true;
    setChange(null);
    notMoved(api.workflowChange(task.id)).then(
      (found) => live && (setChange(found), setError(null)),
      (err) => live && setError(`Muxxy could not read the change: ${errorText(err).replace(/\.$/, "")}. Press Read it again.`),
    );
    return () => {
      live = false;
    };
    // updated_at: a fix run that changed the file again waits with another change.
  }, [waits, task.id, task.updated_at, reads]);
  if (!waits) return null;
  if (approved && (!change || change.digest === approved)) {
    return <Text size="sm" mb="md" role="status" data-testid="workflow-approved">You approved the change. Muxxy is pushing it.</Text>;
  }

  async function act(action: () => Promise<Task>, digest = "") {
    setBusy(true);
    setError(null);
    try {
      const changed = await action();
      setApproved(digest);
      onChanged(changed);
    } catch (err) {
      setError(errorText(err));
      setReads((n) => n + 1);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Alert color="yellow" mb="md" icon={<IconShieldCheck size={18} />} title="Approve this workflow change" data-testid="workflow-approval">
      <Stack gap="sm">
        <Text size="sm">GitHub runs this change with the repository's secrets as soon as Muxxy pushes it. Muxxy has not pushed it yet.</Text>
        {change && (
          <ScrollArea.Autosize mah="50vh" type="auto">
            <Code block data-testid="workflow-diff">{change.diff}</Code>
          </ScrollArea.Autosize>
        )}
        {error && <Text size="sm" c="red" role="alert">{error}</Text>}
        <Group gap="sm">
          {change && (
            <Button size="xs" color="teal" loading={busy} leftSection={<IconShieldCheck size={14} />} onClick={() => void act(() => notMovedSend(api.approveWorkflowChange(task.id, change.digest)), change.digest)}>
              Approve and push
            </Button>
          )}
          {!change && error && <Button size="xs" variant="default" onClick={() => setReads((n) => n + 1)}>Read it again</Button>}
          <ConfirmButton
            size="xs"
            variant="default"
            color="red"
            label="Cancel task"
            title="Cancel this task?"
            says="The task ends, and Muxxy does not push its work."
            confirm="Cancel task"
            onConfirm={() => act(() => notMovedSend(api.cancelTask(task.id)))}
          />
        </Group>
      </Stack>
    </Alert>
  );
}
