import { useState } from "react";
import { ActionIcon, Button, Checkbox, Group, Modal, Stack, Text, Tooltip } from "@mantine/core";
import { IconX } from "@tabler/icons-react";
import type { IssueProgress } from "../../api";
import { buttonLabel, described } from "../../commands";
import { ISSUE } from "./issueCommands";
import { Failed } from "../../components/Failed";
import { PartlyDone, useAction } from "../../action";

// Remove an issue from its goal, after saying what that stops. The goal lets the issue go for good: it is not
// taken in again by the goal's label, it no longer counts toward the goal being met, and another goal may
// take it. With "Close it as won't do" ticked, the issue also closes in its tracker, the way that tracker closes
// work that will not be done (planner/close_removed.py). What it does to the issue's task, and whether a pull request with work
// done is left open, is the planner's to say (planner/board.py remove_effect); the dialog draws it.

type Effect = NonNullable<IssueProgress["remove_effect"]>;
// Before the goal's issues are read: nothing is said of a task, and no pull request is left open on purpose.
const UNREAD: Effect = { text: "", leaves_pull_request: false };

// What to do next when the close failed after this press removed the issue.
const LEFT_OPEN = "The issue has left the goal. If it is still open in its tracker, press Close it to try again.";

// Whether an issue can still leave its goal by this button: it has no task yet, or its task is queued or failed.
// A task that runs, or ended any other way, has work the button does not stop.
export function canRemove(taskStatus?: string | null): boolean {
  return !taskStatus || taskStatus === "queued" || taskStatus === "failed";
}

export function RemoveIssue({ goalId, issueRef, effect = UNREAD, onRemoved }: { goalId: string; issueRef: string; effect?: Effect; onRemoved: () => void }) {
  const [asking, setAsking] = useState(false);
  // A failed press is said above the dialog's buttons, with what to do next (action.ts).
  const { busy, failed, act, clear } = useAction();
  const [close, setClose] = useState(false);
  // Removed already: a close that failed is tried again on its own, and the issue is not removed twice.
  const [removed, setRemoved] = useState(false);
  const name = issueRef.replace(/^[a-z]+:/, "");
  function open() {
    clear();
    setAsking(true);
  }
  // Closing the dialog after the issue was removed, and its close failed, still shows it gone.
  function dismiss() {
    setAsking(false);
    if (removed) onRemoved();
  }
  const remove = () =>
    act(async (run) => {
      // Whether this press removed the issue: a close that fails after that leaves the removal done.
      let removedNow = false;
      if (!removed) {
        await run(described(effect.leaves_pull_request ? ISSUE.remove_leaving_pull_request : ISSUE.remove, { goal: goalId, issue: issueRef }));
        setRemoved(true);
        removedNow = true;
      }
      try {
        if (close) await run(described(ISSUE.close_removed, { goal: goalId, issue: issueRef }));
      } catch (err) {
        throw removedNow ? new PartlyDone(err, LEFT_OPEN) : err;
      }
      setAsking(false);
      onRemoved();
    });
  return (
    <span role="presentation" onClick={(e) => e.stopPropagation()} onKeyDown={(e) => e.stopPropagation()}>
      <Tooltip label={buttonLabel(ISSUE.remove)}>
        <ActionIcon variant="default" size="sm" onClick={open} aria-label={`Remove ${name} from the goal`}>
          <IconX size={14} />
        </ActionIcon>
      </Tooltip>
      <Modal opened={asking} onClose={dismiss} title={`Remove ${name} from the goal`}>
        <Stack gap="md" data-testid="remove-issue">
          <Text size="sm">{ISSUE.remove.asks.says}</Text>
          {effect.text && <Text size="sm">{effect.text}</Text>}
          <Checkbox label="Close it as won't do" checked={close} disabled={busy} onChange={(e) => setClose(e.currentTarget.checked)} />
          {failed && <Failed failure={failed} />}
          <Group justify="flex-end">
            <Button variant="default" onClick={dismiss}>Not now</Button>
            <Button color="red" loading={busy} onClick={() => void remove()}>{removed ? "Close it" : ISSUE.remove.asks.confirm}</Button>
          </Group>
        </Stack>
      </Modal>
    </span>
  );
}
