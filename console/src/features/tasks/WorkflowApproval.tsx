import { useState } from "react";
import { Button, ScrollArea, Stack, Text } from "@mantine/core";
import { IconShieldCheck } from "@tabler/icons-react";
import { api, type Task } from "../../api";
import { CodeBlock } from "../../code/Code";
import { DIFF } from "../../code/languages";
import { buttonLabel, described } from "../../commands";
import { ConfirmButton } from "../../components/ConfirmButton";
import { ActionButton } from "../../components/ActionButton";
import type { Run } from "../../action";
import { readNow, useData } from "../../data";
import { offers } from "./TaskManagerPanel";
import { TASK } from "./taskCommands";
import { Offered } from "../../access";
import { Notice } from "../../components/Notice";

// At the top of the page of a task whose push changes a workflow file: the whole change, with the buttons that
// push it or end the task. Nothing is approved that is not on the page: the approval names the change by its
// digest, and the service refuses one for a change made since. Without the change there is no approve button.
// Each button is busy from the press until the page shows the task it answers, with a failure beside it.
export function WorkflowApproval({ task }: { task: Task }) {
  // Shown while the served moves offer the approval (moves.served): the task waits on it.
  const waits = offers(task, "approve_workflow_change");
  // Read again when the task changes: a fix run that changed the file again waits with another change.
  const read = useData(waits ? api.workflowChange(task.id) : null);
  const change = read.data;
  const [approved, setApproved] = useState("");
  if (!waits) return null;
  if (approved && (!change || change.digest === approved)) {
    return <Text size="sm" mb="md" role="status" data-testid="workflow-approved">You approved the change. Muxxy is pushing it.</Text>;
  }
  const error = read.error ? `Muxxy could not read the change: ${read.error.replace(/\.$/, "")}. Press Read it again.` : null;

  // An approval the service refused may be for a change made since: the change is read again.
  const approve = (digest: string) => async (run: Run) => {
    try {
      await run(api.approveWorkflowChange(task.id, digest));
    } catch (err) {
      void readNow(api.workflowChange(task.id));
      throw err;
    }
    setApproved(digest);
  };

  // A served move: drawn for whoever may approve the task's changes (access.ts Offered).
  return (
    <Offered>
    <Notice
      tone="warning"
      mb="md"
      icon={<IconShieldCheck size={18} />}
      title="Approve this workflow change"
      data-testid="workflow-approval"
      action={
        <>
          {change && (
            <ActionButton size="xs" color="teal" leftSection={<IconShieldCheck size={14} />} doing="Approving…" run={approve(change.digest)}>
              Approve and push
            </ActionButton>
          )}
          {!change && error && <Button size="xs" variant="default" loading={read.refreshing} onClick={() => void readNow(api.workflowChange(task.id))}>Read it again</Button>}
          {/* The task's Cancel (taskCommands.ts), with what canceling means here: the change is not pushed. */}
          <ConfirmButton
            size="xs"
            variant="default"
            color="red"
            label={buttonLabel(TASK.cancel)}
            title="Cancel this task?"
            says="The task ends, and Muxxy does not push its work."
            confirm={buttonLabel(TASK.cancel)}
            onConfirm={(run) => run(described(TASK.cancel, { task: task.id }))}
          />
        </>
      }
    >
      <Stack gap="sm">
        <Text size="sm">GitHub runs this change with the repository's secrets as soon as Muxxy pushes it. Muxxy has not pushed it yet.</Text>
        {change && (
          <ScrollArea.Autosize mah="50vh" type="auto">
            <CodeBlock data-testid="workflow-diff" language={DIFF} text={change.diff} />
          </ScrollArea.Autosize>
        )}
        {error && <Text size="sm" c="red" role="alert">{error}</Text>}
      </Stack>
    </Notice>
    </Offered>
  );
}
