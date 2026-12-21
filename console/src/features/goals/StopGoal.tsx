import { useState } from "react";
import { Stack, Text, Textarea } from "@mantine/core";
import { NotSent } from "../../action";
import { buttonLabel, described } from "../../commands";
import { ConfirmButton } from "../../components/ConfirmButton";
import { GOAL } from "./goalCommands";
import { STOP_ICONS, type Stops } from "./stopIcons";

// The longest reason the planner takes (planner/goal_moves.py MAX_STOP_REASON).
const MOST = 1000;

// What a sysadmin may do to another user's goal, which they may not change: Stop it (planner/goal_moves.py stop), and
// on Muxxy's own repo cancel its tasks too (planner/cancel_tasks_api.py). Each is drawn only when the goal's row lists
// it. Its dialog asks for the reason, which the goal's owner reads in a notice and at the top of the goal's page. A
// dialog with no reason sends nothing. The goal pauses as at its owner's pause, until its owner resumes it.
export function StopGoal({ goalId, move = "stop" }: { goalId: string; move?: Stops }) {
  const [reason, setReason] = useState("");
  const command = GOAL[move];
  return (
    <ConfirmButton
      color="red"
      variant="light"
      leftSection={STOP_ICONS[move]}
      label={buttonLabel(command)}
      title={command.asks.title}
      confirm={command.asks.confirm}
      says={
        <Stack gap="sm">
          <Text size="sm">{command.asks.says}</Text>
          <Textarea label="Reason" required autosize minRows={2} maxLength={MOST} value={reason} onChange={(event) => setReason(event.currentTarget.value)} data-autofocus />
        </Stack>
      }
      onConfirm={(run) => {
        const words = reason.trim();
        if (!words) throw new NotSent("Write the reason first.", "The goal's owner reads it.");
        return run(described(command, { goal: goalId, words }));
      }}
    />
  );
}
