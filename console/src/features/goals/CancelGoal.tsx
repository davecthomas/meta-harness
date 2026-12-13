import { useState } from "react";
import { buttonLabel } from "../../commands";
import { TaskName } from "../../components/TaskName";
import { Checkbox, Group, Loader, Stack, Text } from "@mantine/core";
import { IconX } from "@tabler/icons-react";
import { api } from "../../api";
import { READS_AGAIN, useData } from "../../data";
import { ConfirmButton } from "../../components/ConfirmButton";
import { openText } from "../../components/ReadFailed";
import type { Run } from "../../action";
import { GOAL } from "./goalCommands";

// Canceling a goal ends what it has not started, so the button asks first and says what will happen to each
// of the goal's tasks: those not started are canceled, those running are stopped, and finished ones with a pull
// request open are left as they are, linked here. Which is which is the planner's to say, by the rule the cancel
// applies (GET /v1/goals/{id}/cancel-effects); the dialog draws the answer. The dialog is the console's one that
// asks first (ConfirmButton): busy from the press until the page shows the goal canceled, and a failure shown in it.

const count = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

export function CancelGoal({ goalId, createdIssues = false, tracker = "its tracker", onCancel }: {
  goalId: string;
  // Whether the goal's plan created issues in its tracker: canceling can close the open ones too.
  createdIssues?: boolean;
  // What the goal's tracker is called, for the sentence that says where they are closed.
  tracker?: string;
  // Sends the cancel through `run`, and whether to close the issues the plan created.
  onCancel: (run: Run, closeIssues: boolean) => Promise<unknown>;
}) {
  // On unless turned off: issues made for a goal that is canceled are work nobody will do.
  const [closeIssues, setCloseIssues] = useState(true);
  return (
    <ConfirmButton
      color="red"
      variant="light"
      leftSection={<IconX size={16} />}
      label={buttonLabel(GOAL.cancel)}
      title={GOAL.cancel.asks.title}
      says={<CancelEffects goalId={goalId} createdIssues={createdIssues} tracker={tracker} closeIssues={closeIssues} onCloseIssues={setCloseIssues} />}
      onConfirm={(run) => onCancel(run, createdIssues && closeIssues)}
    />
  );
}

// What canceling does, read while the dialog is open: it is drawn only then, so the goal's tasks are read only
// when someone asks to cancel it.
function CancelEffects({ goalId, createdIssues, tracker, closeIssues, onCloseIssues }: {
  goalId: string;
  createdIssues: boolean;
  tracker: string;
  closeIssues: boolean;
  onCloseIssues: (close: boolean) => void;
}) {
  const { data: effect, error: unread } = useData(api.cancelEffects(goalId));
  const unreadText = !effect && unread ? `Muxxy could not read what canceling stops: ${openText(unread)}. You can still cancel the goal. ${READS_AGAIN}` : null;
  return (
    <Stack gap="md" data-testid="cancel-goal">
      <Text size="sm">
        The goal stops picking up new issues.
        {effect && effect.canceled.length > 0 && ` ${count(effect.canceled.length, "task that has not started is", "tasks that have not started are")} canceled.`}
        {effect && effect.stopped.length > 0 && ` ${count(effect.stopped.length, "running task is", "running tasks are")} stopped.`}
        {effect && (effect.canceled.length > 0 || effect.stopped.length > 0) && " Reopening the goal later does not bring them back: it makes new tasks for its open issues."}
      </Text>
      {!effect && !unreadText && <Loader size="xs" />}
      {unreadText && <Text size="sm" c="orange">{unreadText}</Text>}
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
          onChange={(e) => onCloseIssues(e.currentTarget.checked)}
        />
      )}
    </Stack>
  );
}
