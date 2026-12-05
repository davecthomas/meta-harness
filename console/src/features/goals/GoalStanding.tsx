import { say } from "../../said";
import { Alert, Anchor, List, Text } from "@mantine/core";
import { IconHandStop } from "@tabler/icons-react";
import { Link } from "react-router-dom";
import type { GoalStanding as Standing } from "../../api";
import { heldBy, WaitsOnOutside } from "../../components/Outside";
import { when } from "../../components/ui";
import type { Need } from "./needActions";

// A goal that is going nowhere says so at the top of its page: an active goal with work left, none of it
// moving, waits on an operator, and this lists what for, longest waiting first. A goal that is moving, held
// (its status already says that) or done shows nothing here. One an outside system holds says that, calmly.


// The goal's standing in a line, for a list: empty unless it waits on an operator.
export function standingNote(standing: Standing | null | undefined): string {
  return standing?.state === "needs_you" ? `Needs you: ${standing.reason}` : "";
}

// The needs another part of the page says in full: the plan's, in the planner's panel, and the budget's, in
// the budget alert.
const SAID_ELSEWHERE = ["approve_plan", "fix_plan", "answer_plan", "accept_fix", "raise_budget"];

// One alert per cause, by the goal's needs as the one list has them (needsYou.ts). A task the alert above the
// board already explains (explained: the tasks the list asks about) is not listed here again, and a goal whose
// needs are its plan's or its budget's leaves them to the panel and the alert that say them. With nothing
// left of its own to say, this shows nothing.
export function GoalStanding({ standing, explained, needs = [] }: { standing: Standing | null | undefined; explained?: Set<string>; needs?: Pick<Need, "action">[] }) {
  const system = heldBy({ standing });
  if (system) return <Alert color="gray" variant="light" mb="md" data-testid="goal-waits-outside"><WaitsOnOutside system={system} /></Alert>;
  if (!standing || standing.state !== "needs_you") return null;
  const yours = standing.yours.filter((mine) => !explained?.has(mine.task_id));
  const elsewhere = needs.some((need) => SAID_ELSEWHERE.includes(need.action ?? ""));
  if (yours.length === 0 && (standing.yours.length > 0 || elsewhere)) return null;
  return (
    <Alert color="orange" title="This goal needs you" icon={<IconHandStop size={18} />} mb="md" data-testid="goal-standing">
      <Text size="sm">{say(standing.reason)} {say(standing.ask)}</Text>
      {yours.length > 0 && (
        <List size="sm" spacing={4} mt="xs">
          {yours.map((mine) => (
            <List.Item key={mine.task_id}>
              <Anchor component={Link} to={`/tasks/${mine.task_id}`} size="sm">{mine.title}</Anchor>
              <Text span size="sm">: {say(mine.ask || mine.reason)} </Text>
              <Text span size="xs" c="dimmed">(since {when(mine.since)})</Text>
            </List.Item>
          ))}
        </List>
      )}
    </Alert>
  );
}
