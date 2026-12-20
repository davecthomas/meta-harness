import { Text } from "@mantine/core";
import { atLeast, rowLevel } from "../../access";
import type { Goal } from "../../api";
import { forSystemHealth } from "./GoalHistory";

// Who can change a goal, in the server's words for a reader who tries (owners.why_not): a sysadmin for a goal Muxxy
// runs on itself, and its owner for any other.
export function whoChanges(goal: Pick<Goal, "audience" | "owner" | "owner_name" | "created_by">): string {
  if (forSystemHealth(goal)) return "Only a sysadmin can change this goal.";
  return `Only its owner, ${goal.owner_name || goal.owner || goal.created_by}, can change this goal.`;
}

// The line on the page of a goal the viewer can only read, such as a Muxxy dev on a system goal or a sysadmin on
// another user's goal: who can change it. Nothing on a goal the viewer changes.
export function GoalReadOnly({ goal }: { goal: Goal }) {
  if (atLeast(rowLevel(goal), "change")) return null;
  return <Text size="sm" c="dimmed" data-testid="goal-read-only">{whoChanges(goal)}</Text>;
}
