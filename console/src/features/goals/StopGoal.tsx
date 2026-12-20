import { useState } from "react";
import { Stack, Text, Textarea } from "@mantine/core";
import { IconHandStop } from "@tabler/icons-react";
import { NotSent } from "../../action";
import { buttonLabel, described } from "../../commands";
import { ConfirmButton } from "../../components/ConfirmButton";
import { GOAL } from "./goalCommands";

// The longest reason the planner takes (planner/goal_moves.py MAX_STOP_REASON).
const MOST = 1000;

// A sysadmin's Stop of another user's goal (planner/goal_moves.py stop): the one change a sysadmin may make to a goal
// they may not change, and drawn only when the goal's row lists `stop`. Its dialog asks for the reason, which the
// goal's owner reads in a notice and at the top of the goal's page. A dialog with no reason sends nothing. The goal
// pauses as at its owner's pause, until its owner resumes it.
export function StopGoal({ goalId }: { goalId: string }) {
  const [reason, setReason] = useState("");
  return (
    <ConfirmButton
      color="red"
      variant="light"
      leftSection={<IconHandStop size={16} />}
      label={buttonLabel(GOAL.stop)}
      title={GOAL.stop.asks.title}
      confirm={GOAL.stop.asks.confirm}
      says={
        <Stack gap="sm">
          <Text size="sm">{GOAL.stop.asks.says}</Text>
          <Textarea label="Reason" required autosize minRows={2} maxLength={MOST} value={reason} onChange={(event) => setReason(event.currentTarget.value)} data-autofocus />
        </Stack>
      }
      onConfirm={(run) => {
        const words = reason.trim();
        if (!words) throw new NotSent("Write the reason first.", "The goal's owner reads it.");
        return run(described(GOAL.stop, { goal: goalId, words }));
      }}
    />
  );
}
