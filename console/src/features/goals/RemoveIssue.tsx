import { useState } from "react";
import { Anchor, Button, Checkbox, Group, Modal, Stack, Text } from "@mantine/core";
import { api, type IssueProgress } from "../../api";
import { errorText } from "../../components/ReadFailed";
import { notMovedSend } from "../../action";

// Remove an issue from its goal, after saying what that stops. The goal lets the issue go for good: it is not
// taken in again by the goal's label, it no longer counts toward the goal being met, and another goal may
// take it. With "Close it as won't do" ticked, the issue also closes in its tracker, the way that tracker closes
// work that will not be done (planner/close_removed.py). What it does to the issue's task, and whether a pull request with work
// done is left open, is the planner's to say (planner/board.py remove_effect); the dialog draws it.

type Effect = NonNullable<IssueProgress["remove_effect"]>;
// Before the goal's issues are read: nothing is said of a task, and no pull request is left open on purpose.
const UNREAD: Effect = { text: "", leaves_pull_request: false };

export function RemoveIssue({ goalId, issueRef, effect = UNREAD, onRemoved }: { goalId: string; issueRef: string; effect?: Effect; onRemoved: () => void }) {
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [close, setClose] = useState(false);
  // Removed already: a close that failed is tried again on its own, and the issue is not removed twice.
  const [removed, setRemoved] = useState(false);
  const name = issueRef.replace(/^[a-z]+:/, "");
  // Closing the dialog after the issue was removed, and its close failed, still shows it gone.
  function dismiss() {
    setAsking(false);
    if (removed) onRemoved();
  }
  async function remove() {
    setBusy(true);
    setError(null);
    try {
      if (!removed) {
        await notMovedSend(api.removeIssue(goalId, issueRef, effect.leaves_pull_request));
        setRemoved(true);
      }
      if (close) await notMovedSend(api.closeRemovedIssue(goalId, issueRef));
      setAsking(false);
      onRemoved();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  }
  return (
    <span role="presentation" onClick={(e) => e.stopPropagation()} onKeyDown={(e) => e.stopPropagation()}>
      <Anchor component="button" type="button" size="xs" c="dimmed" onClick={() => setAsking(true)} aria-label={`Remove ${name} from the goal`}>
        Remove from goal
      </Anchor>
      <Modal opened={asking} onClose={dismiss} title={`Remove ${name} from the goal`}>
        <Stack gap="md" data-testid="remove-issue">
          <Text size="sm">
            The issue leaves this goal. The goal's label will not add it again, it no longer counts toward the goal being met, and another goal may take it. To bring it back, use Add issues.
          </Text>
          {effect.text && <Text size="sm">{effect.text}</Text>}
          <Checkbox label="Close it as won't do" checked={close} disabled={busy} onChange={(e) => setClose(e.currentTarget.checked)} />
          {error && <Text size="sm" c="red">{error}</Text>}
          <Group justify="flex-end">
            <Button variant="default" onClick={dismiss}>Not now</Button>
            <Button color="red" loading={busy} onClick={() => void remove()}>{removed ? "Close it" : "Remove from goal"}</Button>
          </Group>
        </Stack>
      </Modal>
    </span>
  );
}
