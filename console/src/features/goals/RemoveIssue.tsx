import { useState } from "react";
import { Anchor, Button, Group, Modal, Stack, Text } from "@mantine/core";
import { api, type IssueProgress } from "../../api";

// Remove an issue from its goal, after saying what that stops. The goal lets the issue go for good: it is not
// taken in again by the goal's label, it no longer counts toward the goal being met, and another goal may
// take it. Nothing changes on GitHub. What it does to the issue's task, and whether a pull request with work
// done is left open, is the planner's to say (planner/board.py remove_effect); the dialog draws it.

type Effect = NonNullable<IssueProgress["remove_effect"]>;
// Before the goal's issues are read: nothing is said of a task, and no pull request is left open on purpose.
const UNREAD: Effect = { text: "", leaves_pull_request: false };

export function RemoveIssue({ goalId, issueRef, effect = UNREAD, onRemoved }: { goalId: string; issueRef: string; effect?: Effect; onRemoved: () => void }) {
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const name = issueRef.replace(/^[a-z]+:/, "");
  async function remove() {
    setBusy(true);
    setError(null);
    try {
      await api.removeIssue(goalId, issueRef, effect.leaves_pull_request);
      setAsking(false);
      onRemoved();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }
  return (
    <span onClick={(e) => e.stopPropagation()}>
      <Anchor component="button" type="button" size="xs" c="dimmed" onClick={() => setAsking(true)} aria-label={`Remove ${name} from the goal`}>
        Remove from goal
      </Anchor>
      <Modal opened={asking} onClose={() => setAsking(false)} title={`Remove ${name} from the goal`}>
        <Stack gap="md" data-testid="remove-issue">
          <Text size="sm">
            The issue leaves this goal. The goal's label will not add it again, it no longer counts toward the goal being met, and another goal may take it. Nothing changes in its tracker. To bring it back, use Add issues.
          </Text>
          {effect.text && <Text size="sm">{effect.text}</Text>}
          {error && <Text size="sm" c="red">{error}</Text>}
          <Group justify="flex-end">
            <Button variant="default" onClick={() => setAsking(false)}>Not now</Button>
            <Button color="red" loading={busy} onClick={() => void remove()}>Remove from goal</Button>
          </Group>
        </Stack>
      </Modal>
    </span>
  );
}
