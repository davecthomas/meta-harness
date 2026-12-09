import { errorText } from "../../components/ReadFailed";
import { useState } from "react";
import { TaskName } from "../../components/TaskName";
import { Button, Checkbox, Group, Loader, Modal, Stack, Text } from "@mantine/core";
import { IconX } from "@tabler/icons-react";
import { api } from "../../api";
import type { CancelEffects } from "./api";
import { notMoved } from "../../client";

// Canceling a goal ends what it has not started, so the button asks first and says what will happen to each
// of the goal's tasks: those not started are canceled, those running are stopped, and finished ones with a pull
// request open are left as they are, linked here. Which is which is the planner's to say, by the rule the cancel
// applies (GET /v1/goals/{id}/cancel-effects); the dialog draws the answer.

const count = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

export function CancelGoal({ goalId, createdIssues = false, tracker = "its tracker", onCancel }: {
  goalId: string;
  // Whether the goal's plan created issues in its tracker: canceling can close the open ones too.
  createdIssues?: boolean;
  // What the goal's tracker is called, for the sentence that says where they are closed.
  tracker?: string;
  onCancel: (closeIssues: boolean) => Promise<unknown>;
}) {
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  // On unless turned off: issues made for a goal that is canceled are work nobody will do.
  const [closeIssues, setCloseIssues] = useState(true);
  const [effect, setEffect] = useState<CancelEffects | null>(null);
  const [unread, setUnread] = useState<string | null>(null);
  function open() {
    setAsking(true);
    setEffect(null);
    setUnread(null);
    notMoved(api.cancelEffects(goalId)).then(setEffect, (err) =>
      setUnread(`Muxxy could not read what canceling stops: ${errorText(err)}. You can still cancel the goal. Open this again to see what it stops.`),
    );
  }
  async function confirm() {
    setBusy(true);
    try {
      await onCancel(createdIssues && closeIssues);
      setAsking(false);
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <Button color="red" variant="light" leftSection={<IconX size={16} />} onClick={open}>Cancel goal</Button>
      <Modal opened={asking} onClose={() => setAsking(false)} title="Cancel the goal">
        <Stack gap="md" data-testid="cancel-goal">
          <Text size="sm">
            The goal stops picking up new issues.
            {effect && effect.canceled.length > 0 && ` ${count(effect.canceled.length, "task that has not started is", "tasks that have not started are")} canceled.`}
            {effect && effect.stopped.length > 0 && ` ${count(effect.stopped.length, "running task is", "running tasks are")} stopped.`}
            {effect && (effect.canceled.length > 0 || effect.stopped.length > 0) && " Reopening the goal later does not bring them back: it makes new tasks for its open issues."}
          </Text>
          {!effect && !unread && <Loader size="xs" />}
          {unread && <Text size="sm" c="orange">{unread}</Text>}
          {effect && effect.left.length > 0 && (
            <Stack gap={4}>
              <Text size="sm">
                {count(effect.left.length, "task has a pull request open and is", "tasks have a pull request open and are")} left as {effect.left.length === 1 ? "it is" : "they are"}. You do not have to do anything with {effect.left.length === 1 ? "it" : "them"}. Merge or close {effect.left.length === 1 ? "it" : "them"} on GitHub if you want to:
              </Text>
              <Group gap="xs">
                {effect.left.map((id) => (
                  <TaskName key={id} id={id} />
                ))}
              </Group>
            </Stack>
          )}
          {createdIssues && (
            <Checkbox
              label="Also close the open issues this goal's plan created"
              description={`They are closed in ${tracker} as not planned, each with a note that the goal was canceled. Issues that existed before the goal, and any with a pull request open, are left as they are.`}
              checked={closeIssues}
              onChange={(e) => setCloseIssues(e.currentTarget.checked)}
            />
          )}
          <Group justify="flex-end">
            <Button variant="default" onClick={() => setAsking(false)}>Not now</Button>
            <Button color="red" loading={busy} onClick={() => void confirm()}>Cancel goal</Button>
          </Group>
        </Stack>
      </Modal>
    </>
  );
}
